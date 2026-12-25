#!/usr/bin/env python3
"""Job watcher: checks company job boards and reports NEW openings that match your filters.

Usage:
  python watcher.py                 run the check; sends the report if notifications are set up
  python watcher.py --dry-run       run the check and print the report; saves and sends nothing
  python watcher.py --find "Name"   try to find a company's job-board slug
  python watcher.py --add "Name"    find the slug and add the company to companies.json

No third-party packages are needed (standard library only).
"""
import json
import os
import re
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "companies.json"
SEEN = ROOT / "seen.json"
REPORT = ROOT / "report.md"
HEADERS = {"User-Agent": "Mozilla/5.0 (personal job watcher)"}


def http_json(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


# ---- Fetchers: each returns a list of {"id", "title", "location", "url"} ----

class NoJobsFound(Exception):
    pass


def http_text(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_greenhouse_api(c):
    data = http_json(f"https://boards-api.greenhouse.io/v1/boards/{c['slug']}/jobs")
    return [
        {
            "id": str(j["id"]),
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", "") or "",
            "url": j.get("absolute_url", ""),
        }
        for j in data.get("jobs", [])
    ]


def fetch_greenhouse_html(c):
    """Read the public board page (used for EU boards and boards without the public feed)."""
    import html as htmllib
    host = "job-boards.eu.greenhouse.io" if c.get("region") == "eu" else "job-boards.greenhouse.io"
    slug, out, seen = c["slug"], [], set()
    link = re.compile(
        r'<a\b[^>]*href="([^"]*/' + re.escape(slug) + r'/jobs/(\d+)[^"]*)"[^>]*>(.*?)</a>',
        re.S | re.I,
    )
    for page in range(1, 16):
        url = f"https://{host}/{slug}" + (f"?page={page}" if page > 1 else "")
        try:
            page_html = http_text(url)
        except urllib.error.HTTPError as e:
            if e.code == 404 and page > 1:
                break
            raise RuntimeError(f"HTTP {e.code} for {url}")
        new = 0
        for m in link.finditer(page_html):
            href, jid, inner = m.groups()
            if jid in seen:
                continue
            seen.add(jid)
            new += 1
            parts = [htmllib.unescape(x).strip() for x in re.split(r"<[^>]+>", inner)]
            parts = [x for x in parts if x and x.lower() != "new"]
            out.append({
                "id": jid,
                "title": parts[0] if parts else "",
                "location": parts[1] if len(parts) > 1 else "",
                "url": htmllib.unescape(href) if href.startswith("http") else f"https://{host}{htmllib.unescape(href)}",
            })
        if new == 0:
            break
    if not out:
        raise NoJobsFound("no jobs found on the board page (wrong slug, or the page format changed)")
    return out


def fetch_greenhouse(c):
    if c.get("region") != "eu":
        try:
            return fetch_greenhouse_api(c)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    return fetch_greenhouse_html(c)


def fetch_lever(c):
    data = http_json(f"https://api.lever.co/v0/postings/{c['slug']}?mode=json")
    return [
        {
            "id": str(j["id"]),
            "title": j.get("text", ""),
            "location": (j.get("categories") or {}).get("location", "") or "",
            "url": j.get("hostedUrl", ""),
        }
        for j in data
    ]


def fetch_ashby(c):
    data = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{c['slug']}")
    return [
        {
            "id": str(j["id"]),
            "title": j.get("title", ""),
            "location": j.get("location", "") or "",
            "url": j.get("jobUrl") or j.get("applyUrl", ""),
        }
        for j in data.get("jobs", [])
    ]


def fetch_amazon(c):
    """Experimental: uses the JSON that amazon.jobs' own search page loads."""
    out, offset = [], 0
    while offset < 200:
        q = urllib.parse.urlencode({
            "base_query": c.get("query", "software development intern"),
            "loc_query": c.get("location", "India"),
            "country": c.get("country", "IND"),
            "result_limit": 50,
            "offset": offset,
            "sort": "recent",
        })
        jobs = http_json("https://www.amazon.jobs/en/search.json?" + q).get("jobs", [])
        if not jobs:
            break
        for j in jobs:
            out.append({
                "id": str(j.get("id_icims") or j.get("id")),
                "title": j.get("title", ""),
                "location": j.get("normalized_location") or j.get("location", "") or "",
                "url": "https://www.amazon.jobs" + j.get("job_path", ""),
            })
        offset += 50
    return out


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "amazon": fetch_amazon,
}


# ---- Filtering and scoring ----

def has(word, text):
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def score(job, f):
    """Return a relevance score, or None if the job should be ignored."""
    title, loc = job["title"].lower(), job["location"].lower()
    if any(re.search(p, title) for p in f["exclude_title_patterns"]):
        return None
    if loc:
        if f["locations"] and not any(l in loc for l in f["locations"]):
            return None
        if "india" not in loc and any(b in loc for b in f.get("blocked_locations", [])):
            return None
    if not any(has(w, title) for w in f["tech_words"]):
        return None
    s = sum(w for k, w in f["title_weights"].items() if has(k, title))
    return s if s >= f["min_score"] else None


# ---- State, report, notifications ----

def load_seen():
    return set(json.loads(SEEN.read_text())) if SEEN.exists() else set()


def build_report(found, errors, counts=None):
    lines = [f"Job watcher report - {datetime.now():%d %b %Y}", ""]
    if found:
        lines.append(f"{len(found)} new matching opening(s), best match first:")
        lines.append("")
        for sc, name, j in found[:40]:
            lines.append(f"[{sc}] {name} - {j['title']}")
            lines.append(f"    {j['location'] or 'location not listed'}")
            lines.append(f"    {j['url']}")
        if len(found) > 40:
            lines.append(f"...and {len(found) - 40} more.")
        lines += ["", "Open each link and check batch, CGPA and eligibility before applying."]
    else:
        lines.append("No new matching openings today.")
    if errors:
        lines += ["", "Could not check these (fix the slug or the filters):"] + [f"  {e}" for e in errors]
    if counts:
        lines += ["", "Jobs seen per company: " + ", ".join(f"{k} {v}" for k, v in counts.items())]
    return "\n".join(lines)


def send_telegram(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return False
    for i in range(0, len(text), 3800):
        data = urllib.parse.urlencode({
            "chat_id": chat,
            "text": text[i:i + 3800],
            "disable_web_page_preview": "true",
        }).encode()
        try:
            urllib.request.urlopen(
                urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data),
                timeout=25,
            )
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            raise RuntimeError(f"Telegram replied HTTP {e.code}: {body}")
    return True


def send_email(subject, text):
    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    if not (user and pw):
        return False
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, os.getenv("MAIL_TO") or user
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)
    return True


def notify(report):
    """Try every configured channel; a failure in one never stops the run."""
    sent = False
    for label, fn in (
        ("Telegram", lambda: send_telegram(report)),
        ("Email", lambda: send_email("Job watcher: new openings", report)),
    ):
        try:
            sent = bool(fn()) or sent
        except Exception as e:
            print(f"\n{label} notification FAILED: {type(e).__name__}: {e}")
    if not sent:
        print("\n(No notification was delivered; the report is saved in report.md.)")
    return sent


# ---- Slug finder ----

def find_slugs(name):
    base = re.sub(r"[^a-z0-9]", "", name.lower())
    dashed = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    hits = []
    for slug in dict.fromkeys([base, dashed, base + "hq", base + "inc", base + "ai"]):
        for ats, region in (("greenhouse", None), ("greenhouse", "eu"), ("lever", None), ("ashby", None)):
            try:
                n = len(FETCHERS[ats]({"slug": slug, "region": region}))
                hit = {"ats": ats, "slug": slug, "jobs": n}
                if region:
                    hit["region"] = region
                hits.append(hit)
                label = ats + (" (eu)" if region else "")
                print(f"FOUND  {label:14} slug={slug!r}  ({n} jobs)")
            except (urllib.error.HTTPError, NoJobsFound):
                pass
            except Exception as e:
                print(f"error  {ats} {slug!r}: {e}")
    if not hits:
        print("Nothing found. Open the company's careers page and read the slug from its URL.")
    return hits


# ---- Main ----

def run(cfg, dry_run=False):
    seen = load_seen()
    all_keys, found, errors, counts = set(seen), [], [], {}
    for c in cfg["companies"]:
        if c.get("disabled"):
            continue
        try:
            jobs = FETCHERS[c["ats"]](c)
        except Exception as e:
            where = getattr(e, "url", "") or getattr(e, "filename", "") or ""
            errors.append(f"{c['name']}: {type(e).__name__}: {e}" + (f" [{where}]" if where else ""))
            continue
        counts[c["name"]] = len(jobs)
        for j in jobs:
            key = f"{c['name']}|{j['id']}"
            all_keys.add(key)
            if key in seen:
                continue
            sc = score(j, cfg["filters"])
            if sc is not None:
                found.append((sc, c["name"], j))
        time.sleep(1)
    found.sort(key=lambda x: -x[0])
    report = build_report(found, errors, counts)
    print(report)
    if not dry_run:
        SEEN.write_text(json.dumps(sorted(all_keys)))
        REPORT.write_text(report + "\n")
        if found or errors or cfg.get("notify_when_empty", False):
            notify(report)
    return found, errors


def main():
    args = sys.argv[1:]
    if args[:1] == ["--find"] and len(args) > 1:
        find_slugs(args[1])
        return
    cfg = json.loads(CONFIG.read_text())
    if args[:1] == ["--add"] and len(args) > 1:
        hits = [h for h in find_slugs(args[1]) if h["jobs"] > 0]
        if hits:
            h = hits[0]
            entry = {"name": args[1], "ats": h["ats"], "slug": h["slug"]}
            if h.get("region"):
                entry["region"] = h["region"]
            cfg["companies"].append(entry)
            CONFIG.write_text(json.dumps(cfg, indent=2) + "\n")
            print(f"Added {args[1]} ({h['ats']}, {h['slug']}).")
        return
    run(cfg, dry_run="--dry-run" in args)


if __name__ == "__main__":
    main()
