# Job watcher

Checks company job boards every morning (9:00 IST), finds openings that are NEW since the last check and match your filters, and sends you a short report on Telegram or email. It runs free on GitHub Actions, so your laptop can stay off.

## What it can and cannot do
- Works for companies whose careers page runs on Greenhouse, Lever or Ashby (many startups and mid-size companies do), plus Amazon (experimental).
- Filters by job **title and location only**. It cannot read batch, CGPA or experience rules, so open each link and check eligibility before applying.
- Google, Microsoft, Atlassian and similar sites have no public feed. Use each company's own job-alert emails for those (see below).
- It does not scrape LinkedIn (against its terms). Use LinkedIn's saved-search alerts instead.
- I could not test the live job-board endpoints from where I built this, only the logic with mock data. Run it once by hand (step 4) and check the output.

## Setup (about 20 minutes)
1. Create a **private** GitHub repository and upload everything in this folder, keeping the `.github/workflows/job-watcher.yml` path.
2. Add companies. On your computer, in this folder:
   - `python watcher.py --add "Razorpay"` finds the company's board and adds it to `companies.json`.
   - If nothing is found, open the company's careers page. A URL like `jobs.lever.co/<slug>`, `boards.greenhouse.io/<slug>` or `jobs.ashbyhq.com/<slug>` shows the slug. Add it to `companies.json` by hand.
3. Set up one notification channel in the repo's Settings > Secrets and variables > Actions:
   - **Telegram (easiest):** message @BotFather to create a bot, then add secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (your chat id from @userinfobot).
   - **Gmail:** turn on 2-step verification, create an App Password, then add secrets `SMTP_USER` (your Gmail), `SMTP_PASS` (the app password) and optionally `MAIL_TO`.
4. In the Actions tab, open "Job watcher" and click "Run workflow". Check the log and your Telegram or email. The first run lists every current matching opening once, then only new ones after that.
5. If runs stop after a long quiet period, re-enable the workflow in the Actions tab.

Test on your own computer any time with `python watcher.py --dry-run` (prints the report, saves nothing).

## Tuning the filters (`companies.json`)
- `min_score` is 3, which favours internships and early-career titles. During placement season (Aug to Dec), set it to 2 to include plain "Software Engineer" and SDE-1 titles.
- `title_weights` decides what ranks first. `exclude_title_patterns` drops senior, manager, PhD and non-engineering roles.
- `locations` and `blocked_locations` control where jobs may be.
- Set `"disabled": true` on a company to pause it.

## Companies without a feed
Use the company's own alerts so you still do not check by hand: Amazon (amazon.jobs job alerts), Google Careers email alerts, Microsoft Careers job alerts, Atlassian and Adobe careers alerts, and LinkedIn saved searches (role + India + "past 24 hours").

## Companies already added
Amazon, Sarvam AI, Razorpay, Groww (two boards), CRED, Meesho and PhonePe. Their job-board addresses were taken from each company's own careers pages.

Groww's board is on Greenhouse's EU site, so its entries carry `"region": "eu"`, and the watcher reads that board page directly because the EU site has no public feed. If a board has no public feed (PhonePe), it does the same. `python watcher.py --find "Name"` and `--add "Name"` check both the normal and EU Greenhouse sites.

## Companies to add yourself (their board address is not confirmed)
Run these on your computer and check that the printed company slug really belongs to that company before accepting it:
`python watcher.py --add "HackerRank"`, `"MongoDB"`, `"Databricks"`, `"Postman"`, `"SambaNova"`, `"Uniphore"`, `"Hasura"`, `"Freshworks"`, `"Swiggy"`, `"Juspay"`.
If `--add` finds nothing, that company does not use Greenhouse, Lever or Ashby. Use its own job-alert emails instead (Google, Microsoft, Atlassian, Adobe, Zerodha and Flipkart do not offer a public feed).
