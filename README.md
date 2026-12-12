# Opportunity Scout

Finds tech openings, works out who to email at each company, and writes a short, personal email
for you to review and save to Gmail drafts. Built for NavGurukul placements and partnerships.

**The flow:** Scout → Shortlist → Find contacts → Write draft → Read and edit it → Save to Gmail → Send it yourself.

Nothing is ever sent automatically. Every email lands in your Gmail drafts for you to check first.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # then add at least GEMINI_API_KEY
uvicorn app:app --port 8000
```

Open http://localhost:8000, click **Settings**, and fill in your roles, locations, the "About you"
facts, and what you're offering. The better these facts are, the better the emails.

### Gmail drafts (one time)
1. In Google Cloud Console create a project, enable the **Gmail API**, and create an
   **OAuth client ID** of type *Desktop app*.
2. Download it as `credentials.json` and put it next to `app.py`.
3. The first time you click **Save to Gmail**, a browser window asks you to allow access. After that a
   `token.json` is saved and reused. Both files are git-ignored.

## Where jobs come from

| Source | Key needed | Notes |
|---|---|---|
| Himalayas, Remotive, RemoteOK, Jobicy | No | Remote roles worldwide |
| Arbeitnow, The Muse | No | Mostly Europe and US |
| Adzuna | Free key | The best of these for India: searches each role in each city you list |
| Company boards | No | Add `greenhouse:slug`, `lever:slug`, `ashby:slug`, `workable:slug`, `smartrecruiters:slug`, `recruitee:slug` in Settings |

Company boards are the highest-quality source. Most Indian startups use one of these. Open their careers
page, and if the address is `jobs.lever.co/cred`, add `lever:cred`.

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
