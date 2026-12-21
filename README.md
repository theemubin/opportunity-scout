# Opportunity Scout

Finds tech openings, works out who to email at each company, and writes a short, personal email
for you to review and save to Gmail drafts. Built for NavGurukul placements and partnerships.

**The flow:** Scout → Shortlist → Find contacts → Write draft → Read and edit it → Save to Gmail → Send it yourself.

Nothing is ever sent automatically. Every email lands in your Gmail drafts for you to check first.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app:app --port 8000
```

Open http://localhost:8000. A short **Getting started** checklist shows what's left to set up.

### The AI that writes emails (open source first)
1. **Ollama** (open source, free, runs on your own computer, nothing leaves it). Install from
   https://ollama.com, then run `ollama pull llama3.2`. If Ollama is running, the app uses it.
2. **Gemini** (free key from https://aistudio.google.com/apikey), used only if Ollama isn't running.
3. **OpenAI** or any OpenAI-compatible API, last.

### Keys (no code editing needed)
Open **Settings → Keys and connections** and paste any key: Gemini, OpenAI, Hunter, Adzuna. Keys are
saved in the app's `.env` file on your computer and work straight away. The page only ever shows the last
4 characters of a saved key. To add a new integration later, add one line to `KEYS` in `app.py`.

### Using it
1. **Settings**: write the facts about you and your organisation, and the job titles and places you want.
2. **Find new jobs**: new openings appear under **New**.
3. Click **Write email** on a job. In the window: find who to email, write the email with AI, read it, and
   save it to Gmail drafts (or copy it). Click **Not interested** to hide a job.
   A saved draft waits under **To email**. Once you send it from Gmail, the job moves to **Emailed** by itself
   the next time you open the app (or at the next scheduled run). Gmail can't tell a sent draft from a deleted
   one, so if you delete a draft instead of sending it, move the job back by hand.
4. To do many at once, tick several jobs and click **Find contacts and write emails**.
5. To refer students, use the **experience** filter above the list: *Fits freshers*, *0–1 yrs*, *1–2 yrs*,
   *2–3 yrs*, *3–5 yrs*, *5+ yrs* or *not mentioned*. To stop saving senior jobs at all, set
   **Skip jobs asking for more than … years** in Settings (jobs that don't say are always kept).

### Replies, bounces and follow-ups
For an email you sent from a draft the app saved, the app looks at the same Gmail thread when you open it and at
each scheduled run:
- someone wrote back → the job moves to **Replied** and the company to *In conversation*;
- the mail system said it couldn't deliver it → the job is tagged **Bounced** and the address is marked Bounced,
  so it isn't offered as a good contact again;
- no reply after 5 days → the job is tagged **Follow up**, and the home page counts follow-ups due. Click
  **Followed up** once you've written again. Change the number of days in Settings (0 turns it off).

It reads only who wrote each message, when, and its Gmail labels, never what an email says (Gmail's
*metadata* permission). If you connected Gmail before this was added, connect it again once and allow every box
Google shows; until then everything else keeps working and you mark replies by hand. Emails you sent outside
the app's drafts, or marked Emailed by hand, aren't checked.

### Gmail drafts (one time)
1. In Google Cloud Console create a project, enable the **Gmail API**, and create an
   **OAuth client ID** of type *Desktop app*.
2. Download it as `credentials.json` and put it next to `app.py`.
3. The first time you click **Save to Gmail**, a browser window asks you to allow access. After that a
   `token.json` is saved and reused. Both files are git-ignored.

## Put it online (free): Render + Neon

Use it from your phone or share it with your team. Both services have free plans with no time limit.

- **Render** runs the app. It deploys from this GitHub repo and redeploys on every push.
- **Neon** is the database (Postgres). Jobs, settings, keys pasted in the page and the Gmail sign-in are
  all kept there, because Render's free plan wipes the server's own files on every restart.

On your computer nothing changes: without `DATABASE_URL` the app keeps using `scout.db`.

### 1. Database (Neon)
1. Sign up at https://neon.com (you can use your GitHub account) and create a project.
   Pick the region **AWS Asia Pacific (Singapore)**, the same as the app below.
2. Click **Connect** and copy the connection string. It starts with `postgresql://`.

### 2. App (Render)
1. Sign up at https://render.com with GitHub and allow it to see this repo.
2. Click **New → Blueprint** and choose this repo. Render reads `render.yaml` and asks for:
   - `DATABASE_URL`: the Neon connection string.
   - `APP_PASSWORD`: a long password. Anyone with it can use the app, your keys and your Gmail.
   - `GEMINI_API_KEY`: a free key from https://aistudio.google.com/apikey (Ollama can't run on Render).
   - `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`: leave empty for now (step 4).
3. Wait for the first deploy, then open the address Render shows (like `https://opportunity-scout.onrender.com`)
   and log in.

To bring the jobs and settings you already have on this computer, run once:

```bash
DATABASE_URL='postgresql://...' python copy_to_online.py
```

### 3. Find new jobs on a schedule (GitHub Actions)
The free plan sleeps after 15 minutes without visitors, so the app can't run its own timer.
`.github/workflows/scout.yml` wakes it twice a day (09:00 and 18:00 India time) and asks it to search. In GitHub, open
**Settings → Secrets and variables → Actions** and add two repository secrets:
- `SCOUT_URL`: the Render address, e.g. `https://opportunity-scout.onrender.com`
- `CRON_SECRET`: copy the value Render made for `CRON_SECRET` (Render → your service → Environment).

Run it once by hand from the **Actions** tab to check. GitHub stops scheduled runs in a repo with no
activity for 60 days; push anything to restart them.

### Daily email digest
After each scheduled search (09:00 and 18:00 India time) the app emails you the new India / fresher jobs:
role, company, city, experience, salary, a short snapshot, skills, company website, job link, who to email,
and whether you've written to the company before. An email only goes out when there's something new.

1. Connect Gmail (step 4 below): the digest is sent from your own Gmail. No Gmail? Add a free Resend key
   (https://resend.com; without your own domain it can only send to the address you signed up with) or any
   mail server under Settings → Keys and connections.
2. Settings → Keys and connections → **Send the digest to**: your email address (several: separate with commas).
3. Click **Send digest now** in Settings to try it.

### Automatic Gmail drafts
With each digest, the app writes a **hiring partnership** email for each new job whose address is confirmed
(in the job post, on the company's own site, or added by you; never a guess) and saves it to your Gmail
drafts. Nothing is sent. The email says where you saw the role and what it needs, introduces your
organisation, its purpose and what students learn (only from Settings → About you), and asks to collaborate
and to consider your students. One draft per company; companies you've written to before, or marked Partner or
Not interested, are skipped; at most 8 a run. The job moves to "To email" with a "Draft in Gmail" tag.

The digest has a **Drafts waiting in your Gmail** section listing every draft not yet sent (new ones marked).
After you send one from Gmail, the job moves to Emailed by itself. Turn this off, or change what the email asks
for, under Settings ("Write a Gmail draft…" and "Hiring partnership email"). It needs About you filled in, an AI
key (Gemini) and Gmail connected; Settings says which is missing.

### Slack (optional)
Under Settings → Keys and connections → Slack, paste either:
- a **Slack token** and **channel**. Use a bot token (`xoxb-…`) from a Slack app with the `chat:write`
  permission, and invite the bot to the channel. A user token (`xoxp-…`) also works and posts as you. Tokens
  starting `xoxe.` expire in about 12 hours, so they stop working before the next run. **Check Slack** tells
  you whose token it is and whether it works; or
- a **Slack webhook address** (`https://hooks.slack.com/services/…`, from the app's Incoming Webhooks).

The same digest then also goes to Slack.

### Daily Slack digest
After each scheduled search, the app posts the new jobs that are **in India or open to India** and
**fit freshers** to a Slack channel. Each job shows the role and company, location, experience, salary,
a two-line snapshot and key skills from the post, the company website, the full job description link,
and up to three email addresses with where each came from (job post, HR inbox, or a guess).

1. In Slack, go to https://api.slack.com/apps → **Create New App** → From scratch, pick your workspace.
2. **Incoming Webhooks** → turn on → **Add New Webhook to Workspace** → pick the channel.
3. Copy the address (`https://hooks.slack.com/services/...`) and paste it in the app under
   **Settings → Keys and connections → Slack webhook address**. Click **Send to Slack now** to test.

Cities: each job in India shows its city (about 70 cities are known, with other spellings such as
Bangalore/Bengaluru and Gurgaon/Gurugram). Filter by city on the main page, and under Settings list the
cities you want in Slack ("Slack digest: only office jobs in these cities"). Remote jobs open to India are
always sent, since they can be done from any city.

How India is decided: the job's location names India or an Indian city or state → *India*. Remote and
open worldwide or APAC, or the post says it hires in India or works IST hours → *Remote, open to India*.
Plain "Remote" with nothing more → *Remote, region not said* (not sent to Slack). Anything else →
*Outside India*. Freshers: the years the post asks for (0–1), words like "freshers" or "entry level", or
the title (Intern, Junior, Graduate). Posts that don't say how much experience are included. Change the
limit under Settings → "Slack digest: jobs asking for at most … years". Each job is sent once; at most
15 go in one message and the rest wait for the next run.

### Company directory (kept for future outreach)
Click **Companies** at the top. Every company the app learns about is kept in the database, with:
- its website, what it does, the cities it hires in, and a status: New, Contacted, In conversation,
  Partner or Not interested
- everyone found or added there: email, name, role, where the address came from, and when you emailed them
- every email sent: date, address, role and subject, and every job saved for the company
- your own notes

It grows by itself. Each contact lookup (yours, or the twice-daily Slack run) adds the company and its people,
and each email sent (a Gmail draft you sent, or moving a job to Emailed) is recorded. Saving a draft alone
doesn't count as contacting the company. A company moves to Contacted or
In conversation as its jobs move to Emailed, Replied or Interview. Partner and Not interested are only set by
you and are never overwritten. Add people you know (from LinkedIn, a referral, an event) under the company:
they're offered as contacts for every future job there. When a company you've written to before posts a new
job, the email screen and the Slack digest say so. **Download companies (CSV)** gives one row per person;
**Download all jobs (CSV)** is next to it.

To write to a company that has no job open, open it under **Companies** and click **Write email**. That adds it
under **To email** as "Partnership with <company>", with its best contact already picked, and the email that's
written introduces your organisation and proposes working together (hiring, internships, a session) instead of
answering a job post. From there it works like any job: save it to Gmail, and sending, replies and follow-ups are
tracked. It isn't sent to Slack as a new job.

### 4. Gmail online (one time)
1. In Google Cloud Console (https://console.cloud.google.com), in your project with the **Gmail API**
   enabled, create an **OAuth client ID** of type **Web application**.
2. Under **Authorized redirect URIs** add your address followed by `/auth/gmail/callback`, e.g.
   `https://opportunity-scout.onrender.com/auth/gmail/callback`.
3. On the **OAuth consent screen**, choose **Internal** if you use a Google Workspace account (like
   @navgurukul.org). With **External** in testing mode, add yourself as a test user, and Google ends the
   sign-in every 7 days, so you click Connect Gmail again.
4. Put the client ID and secret in Render as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
5. In the app, click **Connect Gmail** (Getting started, or Settings → Gmail) and allow access.
6. For the Google Sheet (Settings → Google Sheet), also enable the **Google Sheets API** in the same project.
   The connected Google account must be able to edit the sheet. After each run, new opportunities are added to
   the tab as rows; rows already there are never changed.

### What's different online
- **Waking up:** the first visit after 15 quiet minutes takes about a minute.
- **Keys:** keys pasted in Settings are saved in the database. Keys set in Render also work.
- **Attachments:** the server can't see files on your computer, so attachments only work when you run the
  app on your computer for now.
- **Limits:** Render gives 750 free hours a month, enough for one app. Neon gives 1 GB of storage.

## Where the data comes from

Everything in the first layer is free and open: public job APIs, the company's own public website, and
open-source software. Paid services are only a backup.

### Job openings

Last checked live on 13 Dec 2026 (use **Test job sites** in the app to check again).

| Website | How we read it | Key | Salary | Status |
|---|---|---|---|---|
| himalayas.app | Search API, per role and country | No | Sometimes | Working. Best free source for India and remote |
| arbeitnow.com | Public API, latest 900 posts | No | No | Working. Mostly Germany |
| remoteok.com | Public API, searched by tag | No | Sometimes | Working. Mostly US-only roles |
| jobicy.com | Public API, searched by tag | No | Often | Working. Mostly region-limited roles |
| remotive.com | Public API | No | Often | Off by default: now returns the same ~12 jobs whatever you search |
| adzuna.in (api.adzuna.com) | Official API, best for India | Free key | Often | Needs ADZUNA_APP_ID and ADZUNA_APP_KEY |
| themuse.com | | | | Removed: its public API now returns 404 |
| Greenhouse (boards.greenhouse.io) | Company's public job board API | No | No | Working |
| Lever (jobs.lever.co) | Company's public job board API | No | Sometimes | Working |
| Ashby (jobs.ashbyhq.com) | Company's public job board API | No | Sometimes | Working |
| Workable (apply.workable.com) | Company's public job board API | No | No | Working |
| SmartRecruiters | Company's public job board API | No | No | Working, but no description |
| Recruitee (*company*.recruitee.com) | Company's public job board API | No | Sometimes | Working |

For every job we keep: role, company, location, salary (when given), date posted, job type, level,
category, the full description and the link to the real job page. Jobs older than 30 days are skipped
(change it in Settings).

**Experience asked for** is read from the post itself ("2-4 years of experience", "Experience: 1 - 3 Yrs",
"minimum two years", "freshers can apply", "6 months"). Year counts only count when the word
*experience* (or similar) is nearby, so "founded 10 years ago" is ignored. If the post never says, we
guess from the title (Intern, Junior, Senior, Lead…) or the job site's level field, and the card says
"guessed". In a live test of 108 matching jobs, 75 stated it, 30 were guessed and 3 had nothing.

We don't scrape LinkedIn, Naukri, Indeed, Instahyre, Wellfound, Cutshort or Internshala. They have no
public API, their terms forbid scraping, and they block it.

### Email addresses (in this order)

| Layer | Where | Cost |
|---|---|---|
| 1 | The job post itself (recruiters often put their email in it) | Free |
| 2 | The company's official website: home, careers, jobs, contact, about, team, support and privacy/terms pages, plus any of those listed in its sitemap.xml. Also reads addresses hidden in page data. Follows the site to its new domain if it moved (micro1.io → micro1.ai). Follows robots.txt, max ~15 pages, pauses between pages | Free |
| 3 | Standard inboxes (`careers@`, `hr@`, `jobs@`) if the domain can receive mail (DNS MX check) | Free, marked *guess* |
| 4 | hunter.io, only if 1 to 3 found no HR address and you set a key; once per company | Paid (25 free a month) |

### Tools we use

| Tool | What for | Open source |
|---|---|---|
| Python, FastAPI, Uvicorn | The app and its web page | Yes |
| httpx | Reading job APIs and company websites | Yes |
| Python's own `re`, `html`, `urllib.robotparser` | Pulling emails out of pages, respecting robots.txt | Yes |
| dnspython | Checking a domain can receive email | Yes |
| SQLite | Storing jobs and company contacts on your computer | Yes |
| APScheduler | Re-checking for jobs every few hours | Yes |
| Ollama + Llama 3.2 | Writing emails on your own computer | Yes (first choice) |
| Gemini / OpenAI | Writing emails, if Ollama isn't running | No (backup) |
| Hunter.io | Finding emails, if the free layers find none | No (backup) |
| Gmail API | Saving emails to your drafts | No (Google's) |
| Google Sheets API | Adding opportunities to your outreach sheet | No (Google's) |

## More about job sources

| Source | Key needed | Notes |
|---|---|---|
| Himalayas, RemoteOK, Jobicy | No | Remote roles worldwide |
| Arbeitnow | No | Mostly Europe |
| Adzuna | Free key | The best of these for India: searches each role in each city you list |
| Company boards | No | Add `greenhouse:slug`, `lever:slug`, `ashby:slug`, `workable:slug`, `smartrecruiters:slug`, `recruitee:slug` in Settings |

Company boards are the highest-quality source. Most Indian startups use one of these. Open their careers
page, and if the address is `jobs.lever.co/cred`, add `lever:cred`.
Or let the app find them: in **Settings → Job sites**, list company websites (one per line, up to 15 at a
time) and click **Find their careers pages**. It reads each home page and careers page, follows where they lead,
adds any Greenhouse, Lever, Ashby, Workable, SmartRecruiters or Recruitee board it finds, and says how many jobs
each has open now. Click **Save** to keep them. A company that lists jobs only on its own site has no board to add.
For Indian jobs beyond these boards, add a free Adzuna key (see the table above): it searches each role in each
of your cities.

Jobs are kept when a role matches a whole word in the title (so "react" won't match "Reactive") and the
location matches one of yours. "Remote" only matches roles open worldwide, not "Remote, US only".
The same job posted on two sites is stored once.

## How contacts are found (without burning Hunter credits)

1. **The job post**, which often contains the recruiter's own address. This is ranked highest.
2. **The company's website**: the home page plus careers, jobs, contact, about and team pages (about 12
   pages at most, with a short pause between them, following the site's robots.txt). It reads `mailto:`
   links, plain addresses, `name [at] company [dot] com` and Cloudflare-hidden addresses, then ranks
   HR and careers inboxes and people with recruiting titles above general `info@` inboxes.
3. **Standard mailboxes** (`careers@`, `hr@`, `jobs@`) if the domain accepts email. These are labelled
   *guess*. Nobody can confirm a mailbox exists without emailing it, so treat them as a last resort.
4. **Hunter**, only if steps 1 to 3 found no HR address and `HUNTER_API_KEY` is set.

Results are **cached per company**, so ten openings at one company cost one website visit and at most one
Hunter search. "Look again" re-reads the website but never spends a second Hunter credit on the same company.

If a company's website can't be worked out, type it into the card's *Company website* box.

## The emails

Choose per job (or set a default):
- **Placement**: "you're hiring for X; we have trained engineers who fit, can I send profiles?"
- **Collaboration**: introduces the organisation and proposes a partnership (hiring, internships, sessions).

To keep drafts from sounding AI-written or cold, the writer:
- uses only the facts you put in Settings (it is told not to invent numbers or claims)
- refers to one concrete detail from the job post or the company's own website
- keeps emails to 70 to 130 words with one small ask, no stock openers ("I hope this finds you well"),
  no buzzwords, no em dashes, no exclamation marks
- checks the draft for those things and rewrites it once if any slip through
- copies your tone if you paste in an email you wrote yourself (Settings → "An email you wrote yourself")
- uses the person's first name when it's known, and any personal note you add on the card

Attachments (a students' profile PDF, a partnership deck) can be set per email type in Settings as file
paths. They're attached to the Gmail draft.

**Select several jobs → "Find contacts and write drafts"** does the whole batch. Then read each one.

## Be a good sender

- Send from your own address, a few emails a day, and follow up once at most. Bulk sending from a new
  address gets it flagged as spam fast.
- Under India's DPDP Act and GDPR in Europe, contacting people at their work address about a relevant
  business matter is generally fine, but stop if someone asks you to and don't store more than you need.
  (This isn't legal advice.)

## Tests

```bash
pip install pytest && python -m pytest -q
```
The tests use fake websites and API responses, so they run offline.
