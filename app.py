"""Opportunity Scout: finds roles on public job APIs, finds who to email, drafts personal outreach,
and saves it to Gmail drafts for you to review and send."""
import os, re, json, base64, sqlite3, csv, io, mimetypes, hmac, hashlib, time, asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urljoin
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, RedirectResponse, JSONResponse, PlainTextResponse, HTMLResponse

import sources, contacts, writer, digest, sheet

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
# Render "Secret Files" land in /etc/secrets. A .env put there works the same as Environment variables.
load_dotenv("/etc/secrets/.env")

def drop_comment_values():
    """'KEY=   # free key: ...' is read by dotenv as the value '# free key: ...'. Treat it as not set."""
    from dotenv import dotenv_values
    for k, v in dotenv_values(HERE / ".env").items():
        if (v or "").strip().startswith("#") and os.environ.get(k, "").strip().startswith("#"):
            os.environ.pop(k, None)
drop_comment_values()
DB, CFG = str(HERE / "scout.db"), HERE / "config.json"
# Online (e.g. Render + Neon), DATABASE_URL points at Postgres and everything is kept there, because the
# server's own files are wiped on every restart. On your computer it's empty and scout.db is used.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
HOSTED = bool(DATABASE_URL)
ON_RENDER = bool(os.getenv("RENDER"))
STAGES = ("Found", "Shortlisted", "Emailed", "Replied", "Interview", "Closed")

@asynccontextmanager
async def lifespan(app):
    """Re-scouts on a timer while the app runs. Set SCOUT_EVERY_HOURS=0 to turn it off.
    Off by default on Render: the free plan sleeps, so a GitHub Action calls /api/cron/scout instead."""
    hours = float(os.getenv("SCOUT_EVERY_HOURS", "0" if ON_RENDER else "6"))
    sched = None
    if hours > 0:
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(); sched.add_job(scout, "interval", hours=hours); sched.start()
    yield
    if sched: sched.shutdown(wait=False)

app = FastAPI(lifespan=lifespan)

DEFAULT_CFG = {
    "roles": ["frontend", "backend", "full stack", "react", "node", "software engineer", "web developer"],
    "locations": ["India", "Remote"],
    "sources": {name: name not in sources.OFF_BY_DEFAULT for name in sources.AGGREGATORS},
    "boards": list(sources.SUGGESTED_BOARDS),   # "greenhouse:groww", "lever:cred", "ashby:...", "workable:...", ...
    "greenhouse": [],    # older settings, still read
    "lever": [],
    "default_mode": "placement",
    "max_age_days": 30,  # skip posts older than this (0 = keep all)
    "max_experience": None,  # skip posts asking for more years than this (None = keep all)
    "digest_max_experience": 1,  # Slack digest: jobs asking for at most this many years (or not saying)
    "digest_size": 15,           # Slack digest: most jobs in one message
    "digest_cities": [],         # Slack digest: only office jobs in these cities (empty = all of India)
    "digest_email": "",          # where the daily digest is emailed (several: separated by commas)
    "follow_up_days": 5,         # an email with no reply after this many days shows "Follow up" (0 = off)
    "profile": ("I'm [Your name], [your role] at NavGurukul Foundation, a non-profit that trains young people "
                "from underserved communities as software engineers through a free, residential programme. "
                "Our students build real projects in [React / Node / Python].\n"
                "Sign off with: [Your name], [Title], NavGurukul Foundation, [phone]"),
    "pitch_placement": ("We can share 3 to 5 student profiles matched to the role, with GitHub links. "
                        "[There's no placement fee.]"),
    "pitch_collaboration": ("We're looking for hiring partners: companies who interview our graduates each "
                            "cohort, and can offer internships or a guest session for students."),
    "pitch_partnership": ("We'd love to become a hiring partner: we can share 3 to 5 profiles of students matched to "
                          "this role, with their GitHub projects, and set up interviews when it suits you. "
                          "[There's no placement fee.] We're also open to internships or a guest session."),
    "style_sample": "",
    "attachments": {"placement": [], "collaboration": [], "partnership": []},
    # After each digest, write a hiring-partnership email for each new job with a confirmed address
    # (published by the company, not a guess) and save it to Gmail drafts. Nothing is sent.
    "auto_draft": True,
    "org_website": "navgurukul.org",   # read by the AI to write "About you" when it's still the template
    "auto_draft_max": 8,       # most drafts per run
    # After each run, opportunities are added to this Google Sheet tab (one row per job, never changed afterwards).
    "sheet_url": "https://docs.google.com/spreadsheets/d/1zwSVYbvvGoL1bLykM0GdRmCsGhb4DLcTICyamLlFDB0/edit",
    "sheet_tab": "Mubin",
    "sheet_only_fits": True,   # only jobs that fit the digest (India, freshers); False = every job found
}
LIST_KEYS = ("roles", "locations", "boards", "greenhouse", "lever", "digest_cities")
TEXT_KEYS = ("profile", "pitch_placement", "pitch_collaboration", "pitch_partnership", "style_sample", "org_website",
             "sheet_url", "sheet_tab")

def digest_email():
    """Where the digest is emailed: Settings, or else DIGEST_EMAIL_TO (set in Render, or saved as a key earlier)."""
    return (cfg().get("digest_email") or os.getenv("DIGEST_EMAIL_TO", "")).strip()

# ---------- storage ----------

class db:
    """One database connection, used as `with db() as c: c.execute(...)`. It commits and closes at the end.
    Write SQL with ? placeholders and portable SQL: it runs on SQLite (local) and Postgres (online).
    Rows come back as plain dicts on both."""
    def __init__(self):
        if DATABASE_URL:
            import psycopg
            from psycopg.rows import dict_row
            # prepare_threshold=None: Neon's pooled address doesn't keep prepared statements between queries.
            self.c = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=20, prepare_threshold=None)
        else:
            self.c = sqlite3.connect(DB, timeout=30)
            self.c.row_factory = lambda cur, row: {d[0]: v for d, v in zip(cur.description, row)}

    def execute(self, sql, params=()):
        if DATABASE_URL: sql = sql.replace("%", "%%").replace("?", "%s")
        return self.c.execute(sql, tuple(params))

    def __enter__(self): return self

    def __exit__(self, err, *_):
        try:
            self.c.commit() if err is None else self.c.rollback()
        finally:
            self.c.close()

def rows(sql, params=()):
    with db() as c: return c.execute(sql, params).fetchall()

def row(sql, params=()):
    found = rows(sql, params)
    return found[0] if found else None

def migrate():
    with db() as c:
        c.execute("""create table if not exists jobs(id text primary key, title text, company text,
          url text, source text, description text, stage text default 'Found',
          contact text default '', draft text default '', created timestamp default current_timestamp)""")
        if DATABASE_URL:
            have = {r["column_name"] for r in c.execute(
                "select column_name from information_schema.columns where table_name='jobs'").fetchall()}
        else:
            have = {r["name"] for r in c.execute("pragma table_info(jobs)").fetchall()}
        for col in ("location", "domain", "website", "contacts", "contact_name", "mode", "note",
                    "salary", "posted", "job_type", "level", "category", "exp_min", "experience",
                    "region", "notified", "city", "gmail_draft", "gmail_draft_id", "gmail_thread_id",
                    "bounced", "followed_up", "in_sheet"):
            if col not in have: c.execute(f"alter table jobs add column {col} text default ''")
        if "region" not in have:  # work out India / not India for jobs saved before this existed
            for r in c.execute("select id,location,description from jobs").fetchall():
                c.execute("update jobs set region=? where id=?",
                          (sources.region(r["location"], r["description"]), r["id"]))
        if "city" not in have:
            for r in c.execute("select id,location from jobs").fetchall():
                c.execute("update jobs set city=? where id=?", (sources.india_city(r["location"]), r["id"]))
        if "experience" not in have:  # read the experience asked for in jobs saved before this existed
            for r in c.execute("select id,title,description,level from jobs").fetchall():
                e = sources.experience(r["title"], r["description"], r["level"])
                c.execute("update jobs set exp_min=?, experience=? where id=?", (e["exp_min"], e["experience"], r["id"]))
        # Old Himalayas ids were whole URLs; a '/' in an id breaks /api/jobs/{id}.
        for r in c.execute("select id from jobs where id like 'him-http%'").fetchall():
            old = r["id"]; new = sources.himalayas_id(old[4:])
            if not c.execute("select 1 from jobs where id=?", (new,)).fetchone():
                c.execute("update jobs set id=? where id=?", (new, old))
        c.execute("""create table if not exists companies(domain text primary key, data text,
          updated timestamp default current_timestamp)""")
        # The company directory: what we know about each company, kept for future outreach.
        if DATABASE_URL:
            have_co = {r["column_name"] for r in c.execute(
                "select column_name from information_schema.columns where table_name='companies'").fetchall()}
        else:
            have_co = {r["name"] for r in c.execute("pragma table_info(companies)").fetchall()}
        for col in ("name", "about", "cities", "status", "notes", "first_seen", "last_contacted"):
            if col not in have_co: c.execute(f"alter table companies add column {col} text default ''")
        new_book = not table_exists(c, "people")
        c.execute("""create table if not exists people(email text primary key, domain text, name text default '',
          title text default '', kind text default '', score integer default 0, source text default '',
          status text default '', first_seen text default '', last_seen text default '', last_emailed text default '')""")
        c.execute("""create table if not exists outreach(id text primary key, domain text, email text, job_id text,
          job_title text, company text, subject text default '', mode text default '', how text default '',
          sent text default '')""")
        if new_book: backfill_book(c)
        # Settings, keys pasted in the page, and the Gmail sign-in. Online there's no other safe place for them.
        c.execute("create table if not exists settings(key text primary key, value text)")

def table_exists(c, name):
    if DATABASE_URL:
        return bool(c.execute("select 1 from information_schema.tables where table_name=?", (name,)).fetchone())
    return bool(c.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone())

def now(): return time.strftime("%Y-%m-%d %H:%M")

# ---------- company directory ----------
# Every company the app learns about, with everyone we found or added there and every email sent, so a
# later job at the same company (or a collaboration email a year from now) starts from what we already know.

COMPANY_STATUSES = ("New", "Contacted", "In conversation", "Partner", "Not interested")
# A job moving to these stages moves its company forward (never back; Partner and Not interested are yours to set).
STAGE_TO_STATUS = {"Emailed": "Contacted", "Replied": "In conversation", "Interview": "In conversation"}

def _merge_list(old, new):
    items = [x for x in (old or "").split(", ") + (new or "").split(", ") if x]
    return ", ".join(dict.fromkeys(items))

def remember_company(c, domain, name="", about="", city=""):
    if not domain: return
    old = c.execute("select name,about,cities,status from companies where domain=?", (domain,)).fetchone()
    if not old:
        c.execute("""insert into companies(domain,data,name,about,cities,status,notes,first_seen,last_contacted)
                     values(?,?,?,?,?,'New','',?,'')""", (domain, "{}", name or "", about or "", city or "", now()))
    else:
        c.execute("update companies set name=?, about=?, cities=?, status=? where domain=?",
                  (old["name"] or name or "", about or old["about"] or "", _merge_list(old["cities"], city),
                   old["status"] or "New", domain))

def remember_people(c, domain, found):
    """Adds or refreshes people at a company. Keeps the best score and any name or title already known."""
    for p in found:
        email = (p.get("email") or "").strip().lower()
        if not email: continue
        old = c.execute("select name,title,kind,score,source from people where email=?", (email,)).fetchone()
        if not old:
            c.execute("""insert into people(email,domain,name,title,kind,score,source,status,first_seen,last_seen,last_emailed)
                         values(?,?,?,?,?,?,?,'',?,?,'')""",
                      (email, domain or email.split("@")[1], p.get("name") or "", p.get("title") or "",
                       p.get("kind") or "", int(p.get("score") or 0), p.get("where") or p.get("source") or "", now(), now()))
        else:
            better = int(p.get("score") or 0) > int(old["score"] or 0)
            c.execute("update people set name=?, title=?, kind=?, score=?, source=?, last_seen=? where email=?",
                      (old["name"] or p.get("name") or "", old["title"] or p.get("title") or "",
                       p.get("kind") if better else old["kind"], max(int(p.get("score") or 0), int(old["score"] or 0)),
                       (p.get("where") or old["source"]) if better else old["source"], now(), email))

def advance_company(c, domain, stage):
    """Moves a company's status forward when one of its jobs moves to Emailed, Replied or Interview."""
    want = STAGE_TO_STATUS.get(stage)
    if not domain or not want: return
    r = c.execute("select status from companies where domain=?", (domain,)).fetchone()
    if not r: return
    cur = r["status"] or "New"
    if cur in ("Partner", "Not interested"): return
    if COMPANY_STATUSES.index(want) > COMPANY_STATUSES.index(cur):
        c.execute("update companies set status=? where domain=?", (want, domain))

def log_outreach(c, j, how, subject=""):
    """Records that we wrote to someone at this company about this job, once per job and address."""
    email = (j.get("contact") or "").strip().lower()
    if not email: return
    domain = j.get("domain") or contacts.domain_of(email.split("@")[1])
    if c.execute("select 1 from outreach where job_id=? and email=?", (j["id"], email)).fetchone(): return
    c.execute("""insert into outreach(id,domain,email,job_id,job_title,company,subject,mode,how,sent)
                 values(?,?,?,?,?,?,?,?,?,?)""",
              (hashlib.sha1(f"{j['id']}|{email}".encode()).hexdigest()[:16], domain, email, j["id"], j.get("title") or "",
               j.get("company") or "", subject, j.get("mode") or "", how, now()))
    remember_company(c, domain, j.get("company") or "", city=j.get("city") or "")
    remember_people(c, domain, [{"email": email, "name": j.get("contact_name") or "", "kind": "other", "where": "you emailed them"}])
    c.execute("update people set status='Emailed', last_emailed=? where email=? and status in ('', 'Emailed')", (now(), email))
    c.execute("update companies set last_contacted=? where domain=?", (now()[:10], domain))
    advance_company(c, domain, "Emailed")

def backfill_book(c):
    """First run: fill the directory from the contact cache and the jobs already saved."""
    for r in c.execute("select domain,data from companies").fetchall():
        data = json.loads(r["data"] or "{}")
        first = c.execute("select company,city from jobs where domain=? order by created", (r["domain"],)).fetchall()
        cities = ""
        for f in first: cities = _merge_list(cities, f.get("city") or "")
        c.execute("update companies set name=?, about=?, cities=?, status='New', first_seen=? where domain=?",
                  (first[0]["company"] if first else "", data.get("about", ""), cities, now(), r["domain"]))
        remember_people(c, r["domain"], data.get("contacts") or [])
    for j in c.execute("""select id,title,company,domain,contact,contact_name,mode,stage,city from jobs
                          where stage in ('Emailed','Replied','Interview') and coalesce(contact,'')<>''""").fetchall():
        log_outreach(c, dict(j), "marked emailed")
        advance_company(c, j["domain"] or contacts.domain_of(j["contact"].split("@")[1]), j["stage"])

def company_summary(domain):
    """What the email dialog and Slack show: status, last contact and how many emails were sent there."""
    if not domain: return None
    r = row("select domain,name,status,last_contacted,notes from companies where domain=?", (domain,))
    if not r: return None
    sent = rows("select email,job_title,sent from outreach where domain=? order by sent desc", (domain,))
    return {**r, "emails_sent": len(sent), "last": sent[0] if sent else None}

def setting(key, default=None):
    r = row("select value from settings where key=?", (key,))
    return r["value"] if r else default

def set_setting(key, value):
    with db() as c:
        if value is None:
            c.execute("delete from settings where key=?", (key,))
        else:
            c.execute("insert into settings(key,value) values(?,?) on conflict(key) do update set value=excluded.value",
                      (key, value))

def load_saved_keys():
    """Online, keys pasted in Settings live in the database. Put them back in the environment on start."""
    if not HOSTED: return
    for r in rows("select key, value from settings where key like 'key:%'"):
        os.environ[r["key"][4:]] = r["value"]
        SAVED_IN_APP.add(r["key"][4:])

SAVED_IN_APP = set()   # keys whose value came from Settings (the database), not from Render

def add_suggested_boards():
    """Adds the suggested companies to settings saved before they existed, once. Lines deleted later stay deleted."""
    try:
        if setting("boards_suggested"): return
        raw = setting("config")
        if raw:
            saved = json.loads(raw)
            have = {b.lower() for b in board_list(saved)}
            saved["boards"] = list(saved.get("boards", [])) + [b for b in sources.SUGGESTED_BOARDS if b.lower() not in have]
            set_setting("config", json.dumps(saved))
        set_setting("boards_suggested", "1")
    except Exception as e:
        print("couldn't add the suggested companies:", type(e).__name__, e)

migrate()
load_saved_keys()

def cfg():
    raw = setting("config")
    saved = json.loads(raw) if raw else (json.loads(CFG.read_text()) if CFG.exists() else {})
    merged = {**DEFAULT_CFG, **saved}
    saved_sources = saved.get("sources", {})
    merged["sources"] = {n: bool(saved_sources.get(n, n not in sources.OFF_BY_DEFAULT)) for n in sources.AGGREGATORS}
    merged["attachments"] = {**DEFAULT_CFG["attachments"], **saved.get("attachments", {})}
    return merged

def job(jid):
    r = row("select * from jobs where id=?", (jid,))
    if not r: raise HTTPException(404, "Job not found")
    d = dict(r)
    d["contacts"] = json.loads(d.get("contacts") or "[]")
    return d

EDITABLE = ("stage", "contact", "draft", "domain", "contact_name", "mode", "note")

def update(jid, **kw):
    with db() as c:
        for k, v in kw.items():
            assert k in EDITABLE + ("contacts", "website")
            c.execute(f"update jobs set {k}=? where id=?", (v, jid))

# ---------- scouting ----------

def board_list(c):
    out = list(c.get("boards", []))
    out += [f"greenhouse:{s}" for s in c.get("greenhouse", [])] + [f"lever:{s}" for s in c.get("lever", [])]
    return list(dict.fromkeys(b.strip() for b in out if ":" in b))

add_suggested_boards()

CAREER_LINK = re.compile(r"career|jobs?\b|join|hiring|work-with-us|open-?roles|openings|vacanc", re.I)

def find_boards(client, website, max_pages=6):
    """Finds a company's job board (Lever, Greenhouse, Ashby...) from its website, by reading the home page and
    its careers pages and following their redirects. Returns lines like ["lever:cred"]."""
    direct = sources.boards_in(website)
    if direct: return direct           # they pasted the board's own address
    domain = contacts.domain_of(website)
    if not contacts.is_employer_domain(domain) or re.fullmatch(r"[\d.]+", domain): return []
    queue, seen, found = [f"https://{domain}/"] + [f"https://{domain}{p}" for p in ("/careers", "/jobs", "/join-us")], set(), []
    while queue and len(seen) < max_pages and not found:
        url = queue.pop(0)
        if url in seen: continue
        seen.add(url)
        try: r = client.get(url, timeout=12, follow_redirects=True)
        except Exception: continue
        found += sources.boards_in(" ".join(str(h.url) for h in r.history) + " " + str(r.url))
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"): continue
        page = r.text[:1_500_000]
        found += sources.boards_in(page)
        if len(seen) == 1:   # careers links on the home page are tried before the usual paths
            here = contacts.domain_of(str(r.url)) or domain
            more = []
            for m in re.finditer(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
                href, label = m.group(1), re.sub(r"<[^>]+>", " ", m.group(2))
                link = urljoin(str(r.url), href)
                if link.startswith("http") and contacts.domain_of(link) == here and CAREER_LINK.search(href + " " + label):
                    more.append(link.split("?")[0])
            queue[0:0] = list(dict.fromkeys(more))[:3]
    return list(dict.fromkeys(found))

def check_board(client, board):
    """How many jobs a board line returns now, or None if the board doesn't answer."""
    kind, slug = board.split(":", 1)
    failed = []
    def get(url):
        try:
            r = client.get(url, timeout=20, follow_redirects=True); r.raise_for_status(); return r.json()
        except Exception: failed.append(url); return None
    try: n = len(list(sources.BOARDS[kind](get, slug)))
    except Exception: return None
    return None if failed else n

def fetch_all(c, only_enabled=True):
    """Runs every job site and company board. Returns {name: {"jobs": [...], "errors": [...]}}."""
    roles, locations = [r.lower() for r in c["roles"]], c["locations"]
    out = {}
    with httpx.Client(timeout=30, headers=sources.UA, follow_redirects=True) as h:
        def runner(name, fn):
            errors = []
            def get(url):
                try:
                    r = h.get(url); r.raise_for_status(); return r.json()
                except Exception as e:
                    msg = f"{type(e).__name__}: {e}".split("app_key")[0][:200]
                    print("fetch failed:", name, msg); errors.append(msg); return None
            def run():
                try: jobs = list({j["id"]: j for j in fn(get)}.values())
                except Exception as e: errors.append(f"{type(e).__name__}: {e}"[:200]); jobs = []
                return {"jobs": jobs, "errors": errors}
            return run

        tasks = {name: runner(name, lambda get, f=f: f(get, roles, locations))
                 for name, f in sources.AGGREGATORS.items() if not only_enabled or c["sources"].get(name, True)}
        for b in board_list(c):
            kind, slug = b.split(":", 1)
            if kind.strip().lower() in sources.BOARDS:
                f = sources.BOARDS[kind.strip().lower()]
                keep = lambda title: sources.role_match(title, roles)
                tasks[b] = runner(b, lambda get, f=f, slug=slug.strip(): f(get, slug, keep))
        with ThreadPoolExecutor(6) as pool:
            futures = {name: pool.submit(t) for name, t in tasks.items()}
        for name, fut in futures.items():
            out[name] = fut.result()
    return out

def wanted(j, c):
    """Company boards list only open jobs, often posted months ago, so the age limit is for job sites only."""
    return (sources.role_match(j["title"], [r.lower() for r in c["roles"]])
            and sources.location_match(j["location"], c["locations"])
            and (j.get("source") in sources.BOARD_SOURCES or sources.recent(j.get("posted", ""), c.get("max_age_days", 30)))
            and fits_experience(j.get("exp_min", ""), c.get("max_experience")))

def fits_experience(exp_min, most):
    """Posts that don't say how much experience they want are kept."""
    return most is None or exp_min == "" or int(exp_min) <= most

def scout():
    c = cfg()
    report, found = {}, []
    for name, res in fetch_all(c).items():
        keep = [j for j in res["jobs"] if wanted(j, c)]
        report[name] = len(keep); found += keep

    added, new_ids = 0, []
    with db() as conn:
        for j in found:
            if not j["title"]: continue
            dup = conn.execute("select 1 from jobs where id=? or (lower(company)=lower(?) and lower(title)=lower(?))",
                               (j["id"], j["company"], j["title"])).fetchone()
            if dup: continue
            conn.execute("""insert into jobs(id,title,company,url,source,description,location,website,mode,
                                             salary,posted,job_type,level,category,exp_min,experience,region,city)
                            values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (j["id"], j["title"], j["company"], j["url"], j["source"], j["description"],
                          j["location"], j["website"], c["default_mode"], j.get("salary", ""), j.get("posted", ""),
                          j.get("job_type", ""), j.get("level", ""), j.get("category", ""),
                          j.get("exp_min", ""), j.get("experience", ""), j.get("region", ""),
                          j.get("city", "")))
            added += 1
    set_setting("last_scout", now())
    return {"added": added, "by_source": report}

# ---------- the digest (email and Slack) ----------

def digest_targets():
    """Where the digest goes: an email address (DIGEST_EMAIL_TO) and/or Slack (SLACK_WEBHOOK_URL)."""
    out = []
    if digest_email(): out.append("email")
    if os.getenv("SLACK_WEBHOOK_URL", "").strip() or slack_token(): out.append("slack")
    return out

def slack_token():
    """(token, channel) when a Slack token and channel are saved, else None."""
    tok, ch = os.getenv("SLACK_TOKEN", "").strip(), os.getenv("SLACK_CHANNEL", "").strip()
    return (tok, ch) if tok and ch else None

def post_to_slack(payload):
    if slack_token(): digest.post_with_token(*slack_token(), payload)
    else: digest.post(os.getenv("SLACK_WEBHOOK_URL").strip(), payload)

def mail_method():
    """How an email can go out: the connected Gmail, a Resend key, or a mail server. '' when none is set up."""
    if load_token(): return "gmail"
    if os.getenv("RESEND_API_KEY", "").strip(): return "resend"
    if os.getenv("SMTP_HOST", "").strip(): return "smtp"
    return ""

def gmail_problem(e):
    """A Google API error in plain words, with what to do about it. '' if it isn't one we recognise."""
    text = str(e)
    status = getattr(getattr(e, "resp", None), "status", None)
    if "accessNotConfigured" in text or "has not been used in project" in text or "it is disabled" in text:
        m = re.search(r"project[ =](\d+)", text)
        link = "https://console.cloud.google.com/apis/library/gmail.googleapis.com" + (f"?project={m.group(1)}" if m else "")
        return ("The Gmail API is switched off in your Google Cloud project. Open " + link +
                ", click Enable, wait a few minutes and try again. No need to reconnect Gmail.")
    if status == 403 and ("insufficient" in text.lower() or "scope" in text.lower()):
        return "Gmail didn't give the app permission to send. Click Connect Gmail again and allow every box Google shows."
    if status == 401 or "invalid_grant" in text:
        return "The Gmail sign-in has expired or was removed. Click Connect Gmail again."
    return ""

def send_email(to, subj, html, text):
    """Sends one email (not a draft). Gmail sends from your own account; it already has permission to."""
    how = mail_method()
    if how == "gmail":
        m = MIMEMultipart("alternative")
        m.attach(MIMEText(text, "plain", "utf-8")); m.attach(MIMEText(html, "html", "utf-8"))
        m["to"], m["subject"] = to, subj
        try:
            gmail().users().messages().send(userId="me", body={"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}).execute()
        except HTTPException:
            raise
        except Exception as e:
            raise RuntimeError(gmail_problem(e) or f"Gmail: {e}"[:300]) from e
    elif how == "resend":
        r = httpx.post("https://api.resend.com/emails", timeout=30,
                       headers={"Authorization": f"Bearer {os.getenv('RESEND_API_KEY').strip()}"},
                       json={"from": os.getenv("DIGEST_EMAIL_FROM") or "Opportunity Scout <onboarding@resend.dev>",
                             "to": [x.strip() for x in to.split(",") if x.strip()], "subject": subj, "html": html, "text": text})
        if r.status_code >= 300: raise RuntimeError(f"Resend said {r.status_code}: {r.text[:200]}")
    elif how == "smtp":
        import smtplib
        m = MIMEMultipart("alternative")
        m.attach(MIMEText(text, "plain", "utf-8")); m.attach(MIMEText(html, "html", "utf-8"))
        sender = os.getenv("DIGEST_EMAIL_FROM") or os.getenv("SMTP_USER", "")
        m["to"], m["subject"], m["from"] = to, subj, sender
        port = int(os.getenv("SMTP_PORT") or 587)
        with (smtplib.SMTP_SSL if port == 465 else smtplib.SMTP)(os.getenv("SMTP_HOST").strip(), port, timeout=30) as srv:
            if port != 465: srv.starttls()
            if os.getenv("SMTP_USER"): srv.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
            srv.send_message(m)
    else:
        raise RuntimeError("No way to send email yet: connect Gmail, or add a Resend key or mail server in Settings.")

# ---------- automatic drafts ----------

CONFIRMED = ("from job post", "hr mailbox", "hr person", "person", "general inbox", "added by you")

def confirmed_contact(j):
    """The best address for a job that the company actually published (or you added), not a guess."""
    found = [c for c in (j.get("contacts") or []) if c.get("email") and c.get("kind") in CONFIRMED]
    chosen = next((c for c in found if c["email"] == j.get("contact")), None)
    return chosen or (sorted(found, key=lambda c: -int(c.get("score") or 0))[0] if found else None)

def profile_is_template(c):
    return "[Your name]" in c["profile"] and "Sign off with: [Your name], [Title], NavGurukul Foundation, [phone]" in c["profile"] \
        or not c["profile"].strip()

def ensure_profile(c):
    """If "About you" is still the template, the AI writes it once from the organisation's website
    (Settings → org_website), keeping [Your name] and [Your role] for you to fill in. Saved for every later draft.
    If the website can't be read, the template is used as it is."""
    if not profile_is_template(c) or not c.get("org_website"): return c
    try:
        domain = contacts.domain_of(c["org_website"])
        pages = read_org_site(domain)
        text = "\n\n".join(f"[{url}]\n{t[:3000]}" for url, t in pages)[:16000]
        org = "NavGurukul Foundation" if "navgurukul" in domain else domain.split(".")[0].title()
        c = {**c, "profile": writer.write_profile(text, "[Your name]", "[Your role]", org)}
        saved = cfg(); saved["profile"] = c["profile"]; set_setting("config", json.dumps(saved))
    except Exception as e:
        print("couldn't write About you from the website:", type(e).__name__, getattr(e, "detail", e))
    return c

def drafts_blocked(c):
    """Why automatic drafts can't be written right now, or ''."""
    if not c.get("auto_draft"): return "turned off in Settings"
    if not (writer.ollama_running() or os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")):
        return "add an AI key (Gemini) first"
    if not load_token(): return "connect Gmail first"
    return ""

def auto_drafts(picked):
    """Writes a hiring-partnership email for each job with a confirmed address and saves it to Gmail drafts.
    One per company per run; skips companies you've already written to, marked Not interested, or that already
    have a draft waiting. Moves the job to 'To email'. Marks each drafted job j["drafted"] for the digest."""
    c = cfg()
    why = drafts_blocked(c)
    if why: return {"drafted": 0, "skipped": why}
    if not any(confirmed_contact(j) for j in picked): return {"drafted": 0}
    c = ensure_profile(c)
    done, errors, companies = 0, [], set()
    waiting = {r["domain"] for r in rows("""select distinct domain from jobs where coalesce(gmail_draft,'')<>''
                                            and stage in ('Found','Shortlisted') and coalesce(domain,'')<>''""")}
    for j in picked:
        if done >= c["auto_draft_max"]: break
        who = confirmed_contact(j)
        dom = j.get("domain") or ""
        if not who or (dom and (dom in companies or dom in waiting)): continue
        book = j.get("company_book") or {}
        if book.get("emails_sent") or book.get("status") in ("Not interested", "Partner"): continue
        full = job(j["id"])
        if full["draft"] or full["stage"] not in ("Found", "Shortlisted"): continue
        about = ""
        if dom:
            saved = row("select about from companies where domain=?", (dom,))
            about = (saved or {}).get("about") or ""
        try:
            text = writer.write({**full, "domain": dom}, "partnership", c["profile"], c["pitch_partnership"],
                                about=about, contact_name=who.get("name") or "", style_sample=c["style_sample"])
            update(j["id"], draft=text, mode="partnership", contact=who["email"], contact_name=who.get("name") or "",
                   stage="Shortlisted")
            save_gmail_draft(job(j["id"]))
        except HTTPException as e:   # Gmail refused: the rest would fail the same way
            errors.append(str(e.detail)); break
        except Exception as e:
            errors.append(f"{j['company']}: {e}"[:200]); continue
        j["drafted"], j["contact"] = True, who["email"]
        companies.add(dom); done += 1
    return {"drafted": done, **({"errors": errors} if errors else {})}

def send_digest(added=0, app_url=""):
    """Sends the jobs not sent before that are in (or open to) India and fit freshers, after looking up who to
    email at each: by email (DIGEST_EMAIL_TO) and/or to Slack (SLACK_WEBHOOK_URL). Marks them sent if at least
    one way worked. Jobs over the size limit wait for the next run. An email only goes out when there's something new."""
    targets = digest_targets()
    if not targets: return {"sent": 0, "skipped": "Add DIGEST_EMAIL_TO (or SLACK_WEBHOOK_URL) in Settings."}
    c = cfg()
    waiting = rows("""select id,title,company,url,description,location,region,city,salary,posted,experience,exp_min,
                      domain,contacts from jobs where coalesce(notified,'')='' and stage not in ('Closed')""")
    fit = [dict(r) for r in waiting if digest.fits(r, c["digest_max_experience"], c["digest_cities"])]
    picked = digest.pick(fit, c["digest_max_experience"], c["digest_size"])

    def with_contacts(j):
        j["contacts"] = json.loads(j.get("contacts") or "[]")
        if not j["contacts"]:
            try:
                res = lookup_contacts(j["id"])
                j["contacts"], j["domain"] = res["contacts"], res["domain"]
            except Exception as e:   # one company's website failing mustn't stop the digest
                print("contact lookup failed:", j["company"], type(e).__name__, e)
        return j
    with ThreadPoolExecutor(5) as pool:
        picked = list(pool.map(with_contacts, picked))
    for j in picked: j["company_book"] = company_summary(j.get("domain"))
    drafts = auto_drafts(picked)

    # Every email waiting in Gmail drafts (written by the app, not yet marked Emailed), newest first.
    pending = rows("""select id,title,company,contact,contact_name,url,domain,gmail_draft from jobs
                      where coalesce(gmail_draft,'')<>'' and stage in ('Found','Shortlisted')
                      order by gmail_draft desc""")
    new_ids = {j["id"] for j in picked if j.get("drafted")}
    pending = [{**d, "new": d["id"] in new_ids} for d in pending]
    result, delivered = {"sent": 0, "waiting": len(fit) - len(picked), "drafts": drafts}, False
    if "email" in targets and (picked or new_ids):
        try:
            send_email(digest_email(),
                       digest.subject(picked, time.strftime("%d %b, %H:%M"), len(new_ids)) + " · Opportunity Scout",
                       digest.email_html(picked, added, len(fit), app_url, pending),
                       digest.email_text(picked, added, len(fit), app_url, pending))
            delivered = True; result["email"] = "sent"
        except Exception as e:
            print("digest email failed:", type(e).__name__, e)
            result["email"] = f"failed: {getattr(e, 'detail', None) or e}"[:400]
    if "slack" in targets:
        try:
            post_to_slack(digest.message(picked, added, len(fit), app_url, pending))
            delivered = True; result["slack"] = "sent"
        except Exception as e:
            print("slack digest failed:", type(e).__name__, e)
            result["slack"] = f"failed: {e}"[:300]
    if not delivered and picked:
        raise RuntimeError("; ".join(f"{k}: {v}" for k, v in result.items() if k in ("email", "slack")) or "Nothing could be sent.")
    if picked:
        stamp = time.strftime("%Y-%m-%d %H:%M")
        with db() as conn:
            for j in picked: conn.execute("update jobs set notified=? where id=?", (stamp, j["id"]))
    result["sent"] = len(picked)
    if delivered or new_ids: set_setting("last_digest", now())
    return result

# ---------- contacts ----------

def lookup_contacts(jid, refresh=False):
    j = job(jid)
    with httpx.Client(headers={"User-Agent": contacts.UA}) as h:
        if not j["domain"]:
            j["domain"] = contacts.detect_domain(h, j)
        saved = row("select data from companies where domain=?", (j["domain"],)) if j["domain"] else None
        old = json.loads(saved["data"]) if saved else None
        if old and not refresh:
            res = contacts.find_contacts(h, j, cached=old)
        else:
            # A refresh re-crawls the website but never spends a second Hunter credit on the same company.
            spent = bool(old and old.get("hunter_used"))
            res = contacts.find_contacts(h, j, hunter_key="" if spent else None)
            if spent:
                kept = [x for x in old["contacts"] if x.get("where") == "hunter.io"]
                seen = {x["email"] for x in res["contacts"]}
                res["contacts"] = sorted(res["contacts"] + [x for x in kept if x["email"] not in seen], key=lambda x: -x["score"])
                res["hunter_used"] = True
    if res["domain"]:
        site_only = [x for x in res["contacts"] if x["where"] != "job post"]
        with db() as c:
            remember_company(c, res["domain"], j["company"], res.get("about", ""), j.get("city", ""))
            c.execute("update companies set data=?, updated=current_timestamp where domain=?",
                      (json.dumps({**res, "contacts": site_only}), res["domain"]))
            remember_people(c, res["domain"], res["contacts"])
            # People saved earlier (added by you, or found for another job) are offered too.
            seen = {x["email"] for x in res["contacts"]}
            for p in c.execute("select email,name,title,kind,score,source from people where domain=?", (res["domain"],)).fetchall():
                if p["email"] not in seen:
                    res["contacts"].append({"email": p["email"], "name": p["name"], "title": p["title"],
                                            "kind": p["kind"], "score": p["score"], "where": p["source"] or "saved"})
            res["contacts"].sort(key=lambda x: -int(x.get("score") or 0))
    best = res["contacts"][0] if res["contacts"] else {}
    changes = {"contacts": json.dumps(res["contacts"]), "domain": res["domain"]}
    if not j["contact"] and best:
        changes.update(contact=best["email"], contact_name=best.get("name", ""))
    update(jid, **changes)
    return {**res, "contact": changes.get("contact", j["contact"])}

# ---------- gmail ----------

# Two ways to connect Gmail:
#  - On your computer: credentials.json (a "Desktop app" OAuth client) next to app.py. The first save opens
#    a browser window, and the sign-in is kept in token.json.
#  - Online: GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET (a "Web application" OAuth client). You click
#    Connect Gmail, Google sends you back to /auth/gmail/callback, and the sign-in is kept in the database.
# compose: save drafts and send the digest. metadata: see who wrote in a thread (sender, date, labels) to notice
# replies and bounces. It can't read what an email says.
GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
GMAIL_METADATA = "https://www.googleapis.com/auth/gmail.metadata"
# spreadsheets: add opportunities to the Google Sheet named in Settings.
SHEETS = "https://www.googleapis.com/auth/spreadsheets"
GMAIL_SCOPES = [GMAIL_COMPOSE, GMAIL_METADATA, SHEETS]
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

def web_client():
    cid, secret = os.getenv("GOOGLE_CLIENT_ID", "").strip(), os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    if not (cid and secret): return None
    return {"web": {"client_id": cid, "client_secret": secret,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token"}}

def load_token():
    if HOSTED: return setting("gmail_token")
    tok = HERE / "token.json"
    return tok.read_text() if tok.exists() else setting("gmail_token")

def save_token(text):
    if HOSTED: set_setting("gmail_token", text)
    else: (HERE / "token.json").write_text(text)

def gmail(interactive=True):
    """The Gmail API. interactive=False never opens a browser window to sign in (for checks that run by themselves)."""
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=google_credentials(interactive))

def google_credentials(interactive=True):
    """The Google sign-in made with Connect Gmail, renewed when it has expired."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google.auth.exceptions import RefreshError
    saved = load_token()
    info = json.loads(saved) if saved else None
    # A sign-in keeps the permissions it was given; asking for more here would make Google refuse to renew it.
    cr = Credentials.from_authorized_user_info(info, info.get("scopes") or GMAIL_SCOPES) if info else None
    if cr and cr.expired and cr.refresh_token:
        try:
            cr.refresh(Request()); save_token(cr.to_json())
        except RefreshError:
            cr = None   # access was removed or expired: sign in again below
    if not cr or not cr.valid:
        cred = HERE / "credentials.json"
        if not HOSTED and cred.exists() and interactive:
            from google_auth_oauthlib.flow import InstalledAppFlow
            cr = InstalledAppFlow.from_client_secrets_file(str(cred), GMAIL_SCOPES).run_local_server(port=0)
            save_token(cr.to_json())
        elif web_client():
            raise HTTPException(400, "Gmail isn't connected, or its sign-in expired. Click Connect Gmail "
                                     "(Getting started or Settings), then try again. If you have to do this every "
                                     "week, your Google sign-in screen is still in Testing: in Google Cloud, open "
                                     "Google Auth Platform > Audience and click Publish app.")
        else:
            raise HTTPException(400, "Gmail isn't set up. See the README: add GOOGLE_CLIENT_ID and "
                                     "GOOGLE_CLIENT_SECRET online, or credentials.json on your computer.")
    return cr

def public_url(request):
    """The address people open, e.g. https://opportunity-scout.onrender.com. Render sets RENDER_EXTERNAL_URL."""
    return (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url)).rstrip("/")

def gmail_flow(request, state=None):
    from google_auth_oauthlib.flow import Flow
    client = web_client()
    if not client: raise HTTPException(400, "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET first (see README).")
    return Flow.from_client_config(client, GMAIL_SCOPES, state=state,
                                   redirect_uri=public_url(request) + "/auth/gmail/callback")

def build_message(to, subject, body, files):
    if not files:
        m = MIMEText(body)
    else:
        m = MIMEMultipart(); m.attach(MIMEText(body))
        for f in files:
            p = Path(f).expanduser()
            if not p.is_absolute(): p = HERE / p
            if not p.is_file(): raise HTTPException(400, f"Attachment not found: {f}")
            ctype = (mimetypes.guess_type(p.name)[0] or "application/octet-stream").split("/", 1)
            part = MIMEBase(*ctype); part.set_payload(p.read_bytes()); encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=p.name); m.attach(part)
    m["to"], m["subject"] = to, subject
    return m

def split_draft(draft, fallback_subject):
    lines = draft.strip().split("\n")
    if lines and lines[0].lower().startswith("subject:"):
        return lines[0].split(":", 1)[1].strip(), "\n".join(lines[1:]).strip()
    return fallback_subject, draft.strip()

# ---------- routes ----------


# ---------- login ----------
# Set APP_PASSWORD to require a password. Online it's required: the app holds your keys and Gmail.
# The sign-in cookie is signed with a key made from the password, so changing the password signs everyone out.
SESSION_COOKIE, SESSION_DAYS = "scout_session", 30
OPEN_PATHS = {"/login", "/logout", "/healthz", "/api/cron/scout"}

def app_password(): return os.getenv("APP_PASSWORD", "")

def _sign(text):
    key = hashlib.sha256(("opportunity-scout:" + (os.getenv("SESSION_SECRET") or app_password())).encode()).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()

def new_session():
    expires = str(int(time.time()) + SESSION_DAYS * 86400)
    return f"{expires}.{_sign(expires)}"

def session_ok(value):
    expires, _, sig = (value or "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(sig, _sign(expires))

@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path in OPEN_PATHS:
        return await call_next(request)
    if not app_password():
        if ON_RENDER:
            return PlainTextResponse("Opportunity Scout is locked: add APP_PASSWORD in Render, under "
                                     "Environment, then open this page again.", status_code=503)
        return await call_next(request)
    if session_ok(request.cookies.get(SESSION_COOKIE, "")):
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "Please log in again."}, status_code=401)
    return RedirectResponse("/login", status_code=303)

LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Log in · Opportunity Scout</title>
<style>
  :root { color-scheme: light dark; --accent: #1f6b55; }
  @media (prefers-color-scheme: dark) { :root { --accent: #6cc6a6; } }
  body { display: grid; min-height: 100dvh; margin: 0; place-items: center; padding: 20px; box-sizing: border-box;
         font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
  form { width: 100%; max-width: 340px; }
  h1 { margin: 0 0 4px; font-size: 22px; }
  p { margin: 0 0 18px; opacity: .75; }
  label { display: block; margin-bottom: 4px; font-weight: 600; font-size: 14px; }
  input, button { box-sizing: border-box; width: 100%; min-height: 48px; padding: 10px 12px; border-radius: 10px; font: inherit; }
  input { border: 1px solid #8884; }
  button { margin-top: 12px; border: 0; background: var(--accent); color: Canvas; font-weight: 600; cursor: pointer; }
  .err { margin: 10px 0 0; color: #c0392b; opacity: 1; }
</style></head><body>
<form method="post" action="/login">
  <h1>Opportunity Scout</h1><p>Enter the password to continue.</p>
  <label for="pw">Password</label>
  <input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
  <button type="submit">Log in</button>
  {error}
</form></body></html>"""

@app.get("/login", response_class=HTMLResponse)
def login_page(): return LOGIN_PAGE.replace("{error}", "")

@app.post("/login")
async def login(request: Request):
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    given = (form.get("password") or [""])[0]
    if not app_password() or not hmac.compare_digest(given.encode(), app_password().encode()):
        await asyncio.sleep(1)   # slows down guessing
        return HTMLResponse(LOGIN_PAGE.replace("{error}", '<p class="err">That password is not right.</p>'),
                            status_code=401)
    res = RedirectResponse("/", status_code=303)
    res.set_cookie(SESSION_COOKIE, new_session(), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                   secure=request.url.scheme == "https" or ON_RENDER)
    return res

@app.get("/logout")
def logout():
    res = RedirectResponse("/login", status_code=303)
    res.delete_cookie(SESSION_COOKIE)
    return res

@app.get("/healthz")
def healthz(): return {"ok": True}

@app.post("/api/cron/scout")
def cron_scout(request: Request):
    """For a scheduler (the GitHub Action in .github/workflows/scout.yml). Needs the CRON_SECRET."""
    secret = os.getenv("CRON_SECRET", "")
    given = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(given.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Wrong or missing CRON_SECRET.")
    result = scout()
    try:   # drafts you've sent since the last run count as emailed before the digest is written
        result["gmail_drafts"] = check_gmail_drafts()
    except Exception as e:
        print("draft check failed:", type(e).__name__, e)
        result["gmail_drafts"] = {"sent": 0, "error": f"{type(e).__name__}: {e}"[:300]}
    try:
        result["gmail_replies"] = check_gmail_replies()
    except Exception as e:
        print("reply check failed:", type(e).__name__, e)
        result["gmail_replies"] = {"replied": 0, "error": f"{type(e).__name__}: {e}"[:300]}
    try:
        result["digest"] = send_digest(result["added"], public_url(request))
    except Exception as e:
        print("digest failed:", type(e).__name__, e)
        result["digest"] = {"sent": 0, "error": f"{type(e).__name__}: {e}"[:300]}
    try:   # after the digest, so the rows carry the emails it looked up
        result["sheet"] = sync_sheet()
    except Exception as e:
        print("sheet sync failed:", type(e).__name__, e)
        result["sheet"] = {"added": 0, "error": f"{type(e).__name__}: {getattr(e, 'detail', e)}"[:300]}
    return result

# ---------- google sheet ----------

SHEET_MAX = 300   # most rows added in one run

def sync_sheet():
    """Adds opportunities not added before to the Google Sheet tab in Settings. A job is added once: rows you
    delete in the sheet stay deleted, and rows already there (same job link) aren't added twice."""
    c = cfg()
    sid, tab = sheet.sheet_id(c.get("sheet_url")), (c.get("sheet_tab") or "").strip()
    if not sid: return {"added": 0, "skipped": "No Google Sheet in Settings."}
    if not tab: return {"added": 0, "skipped": "Add the sheet's tab name in Settings."}
    if not can_edit_sheets():
        return {"added": 0, "needs_reconnect": True,
                "skipped": "Click Connect Gmail again to let the app add rows to Google Sheets."}
    waiting = [dict(r) for r in rows("""select id,title,company,url,source,location,city,region,exp_min,experience,
                                        stage,contact,contacts,created from jobs where coalesce(in_sheet,'')=''
                                        order by created""")]
    if c.get("sheet_only_fits", True):
        waiting = [j for j in waiting if digest.fits(j, c["digest_max_experience"], c["digest_cities"])]
    if not waiting: return {"added": 0}
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    values = build("sheets", "v4", credentials=google_credentials(False), cache_discovery=False).spreadsheets().values()
    try:
        top = values.get(spreadsheetId=sid, range=sheet.tab_range(tab, "A1:Z1")).execute().get("values") or [[]]
        links = values.get(spreadsheetId=sid, range=sheet.tab_range(tab, f"{sheet.col(sheet.LINK)}:{sheet.col(sheet.LINK)}")
                           ).execute().get("values") or []
    except HttpError as e:
        raise HTTPException(400, f"Couldn't open the sheet's tab '{tab}': {sheet_error(e)}")
    if not any(top[0]):   # an empty tab gets the column names first
        values.update(spreadsheetId=sid, range=sheet.tab_range(tab, "A1"), valueInputOption="RAW",
                      body={"values": [sheet.COLUMNS]}).execute()
    there = {r[0].strip() for r in links if r and r[0].strip()}
    new = [j for j in waiting if j["url"] not in there][:SHEET_MAX]
    if new:
        try:
            values.append(spreadsheetId=sid, range=sheet.tab_range(tab, "A1"), valueInputOption="RAW",
                          insertDataOption="INSERT_ROWS", body={"values": [sheet.row(j) for j in new]}).execute()
        except HttpError as e:
            raise HTTPException(400, f"Couldn't add rows to the sheet: {sheet_error(e)}")
    marked = {j["id"] for j in new} | {j["id"] for j in waiting if j["url"] in there}
    with db() as conn:
        for jid in marked: conn.execute("update jobs set in_sheet=? where id=?", (now(), jid))
    return {"added": len(new), "waiting": max(0, len(waiting) - len(marked))}

def sheet_error(e):
    try: msg = json.loads(e.content).get("error", {}).get("message", "")
    except Exception: msg = str(e)
    if "has not been used" in msg or "is disabled" in msg:
        return "the Google Sheets API is off. In Google Cloud, open APIs & Services > Library, find Google Sheets API and click Enable."
    if getattr(e, "status_code", 0) == 403 or "permission" in msg.lower():
        return "the Google account connected with Connect Gmail can't edit this sheet. Share it with that account as Editor."
    return msg[:200]

@app.post("/api/sheet/sync")
def sheet_sync_now(): return sync_sheet()

# ---------- gmail sign-in (online) ----------

@app.get("/auth/gmail")
def gmail_connect(request: Request):
    flow = gmail_flow(request)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    set_setting("gmail_oauth", json.dumps({"state": state, "verifier": flow.code_verifier}))
    return RedirectResponse(url, status_code=303)

@app.get("/auth/gmail/callback")
def gmail_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    pending = json.loads(setting("gmail_oauth") or "{}")
    set_setting("gmail_oauth", None)
    if error or not code or not pending.get("state") or not hmac.compare_digest(state, pending["state"]):
        return RedirectResponse("/?gmail=failed", status_code=303)
    flow = gmail_flow(request, state=state)
    flow.code_verifier = pending.get("verifier")
    try:
        flow.fetch_token(code=code)
    except Exception as e:
        print("gmail sign-in failed:", type(e).__name__, e)
        return RedirectResponse("/?gmail=failed", status_code=303)
    save_token(flow.credentials.to_json())
    return RedirectResponse("/?gmail=connected", status_code=303)

@app.get("/")
def index(): return FileResponse(HERE / "index.html")

# ---------- keys and connections ----------
# Every key the app can use. To add a future integration, add one line here and read it with os.getenv.
# (name, label, group, secret, where to get it, what it's for)
KEYS = [
    ("GEMINI_API_KEY", "Gemini API key", "AI that writes emails", True, "https://aistudio.google.com/apikey",
     "Free. Used only when Ollama (open source, on your computer) isn't running."),
    ("OPENAI_API_KEY", "OpenAI (or compatible) API key", "AI that writes emails", True, "https://platform.openai.com/api-keys",
     "Paid. Used only when Ollama and Gemini aren't available."),
    ("OPENAI_BASE_URL", "OpenAI-compatible address", "AI that writes emails", False, "",
     "Leave empty for OpenAI. For OpenRouter or Groq, paste their API address."),
    ("OLLAMA_MODEL", "Ollama model", "AI that writes emails", False, "https://ollama.com/library",
     "Default llama3.2. Run 'ollama pull <model>' first."),
    ("AI_PROVIDER", "Force one AI", "AI that writes emails", False, "",
     "Leave empty for automatic (open source first). Or: ollama, gemini, openai."),
    ("HUNTER_API_KEY", "Hunter API key", "Finding emails", True, "https://hunter.io/api-keys",
     "Optional backup, 25 free searches a month. Used only when the free search finds no HR email."),
    ("ADZUNA_APP_ID", "Adzuna app ID", "Job sites", False, "https://developer.adzuna.com/signup",
     "Free. Adds the Indian job market."),
    ("ADZUNA_APP_KEY", "Adzuna app key", "Job sites", True, "https://developer.adzuna.com/signup", ""),
    ("RESEND_API_KEY", "Resend API key", "Daily digest", True, "https://resend.com/api-keys",
     "Only if Gmail isn't connected. Free; without your own domain it can only send to the address you signed up with."),
    ("SMTP_HOST", "Mail server (SMTP) host", "Daily digest", False, "",
     "Only if neither Gmail nor Resend is set. e.g. smtp.gmail.com with a Google app password."),
    ("SMTP_PORT", "Mail server port", "Daily digest", False, "", "587 (default) or 465."),
    ("SMTP_USER", "Mail server user", "Daily digest", False, "", ""),
    ("SMTP_PASSWORD", "Mail server password", "Daily digest", True, "", ""),
    ("DIGEST_EMAIL_FROM", "Send the digest from", "Daily digest", False, "",
     "Optional. For Resend, an address on a domain you verified there."),
    ("SLACK_TOKEN", "Slack token", "Slack", True, "https://api.slack.com/apps",
     "Paste a Slack app token: xoxb-… (a bot, best) or xoxp-… (posts as you). Tokens starting xoxe. expire in about "
     "12 hours, so they stop working by the next run. Needs the chat:write permission."),
    ("SLACK_CHANNEL", "Slack channel", "Slack", False, "",
     "Where the digest goes, e.g. #job-alerts or the channel ID (C0123…). For a bot, invite it to the channel first."),
    ("SLACK_WEBHOOK_URL", "Slack webhook address", "Slack", True, "https://api.slack.com/messaging/webhooks",
     "Instead of a token: an Incoming Webhook address (https://hooks.slack.com/services/…)."),
]
KEY_NAMES = {k[0] for k in KEYS}

def masked(name, secret):
    v = os.getenv(name, "")
    if not v: return ""
    return ("…" + v[-4:] if len(v) > 8 else "saved") if secret else v

@app.get("/api/keys")
def get_keys():
    """Never returns a secret in full: only whether it's set and its last 4 characters."""
    return [{"name": n, "label": l, "group": g, "secret": sec, "link": link, "help": h,
             "set": bool(os.getenv(n)), "value": masked(n, sec),
             "source": ("app" if n in SAVED_IN_APP else "server") if os.getenv(n) else ""}
            for n, l, g, sec, link, h in KEYS]

@app.post("/api/keys")
def set_keys(body: dict, request: Request):
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "Send JSON.")
    for name, value in body.items():
        if name not in KEY_NAMES: raise HTTPException(422, f"Unknown key: {name}")
        if not isinstance(value, str) or "\n" in value or len(value) > 500:
            raise HTTPException(422, f"{name} must be one line of text.")
    from dotenv import set_key, unset_key
    env = HERE / ".env"
    if not HOSTED: env.touch(exist_ok=True)
    for name, value in body.items():
        value = value.strip()
        if HOSTED:   # online the server's files don't last, so keys go in the database
            set_setting("key:" + name, value or None)
            if (setting("key:" + name) or "") != value:   # read it back, so a failed save is never silent
                raise HTTPException(500, f"{name} could not be saved in the database. Try again.")
        elif value:
            set_key(str(env), name, value, quote_mode="always")
        else:
            unset_key(str(env), name, quote_mode="always")
        if value: os.environ[name] = value; SAVED_IN_APP.add(name)
        else: os.environ.pop(name, None); SAVED_IN_APP.discard(name)
    return get_keys()

@app.get("/api/status")
def status():
    c = cfg()
    return {"ai": writer.provider(), "hunter": bool(os.getenv("HUNTER_API_KEY")),
            "ai_ready": writer.ollama_running() or bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "profile_ready": "[Your name]" not in c["profile"] and bool(c["profile"].strip()),
            "adzuna": bool(os.getenv("ADZUNA_APP_ID") and os.getenv("ADZUNA_APP_KEY")),
            "gmail": bool(load_token()) or (not HOSTED and (HERE / "credentials.json").exists()),
            "gmail_web": bool(web_client()), "hosted": HOSTED, "login": bool(app_password()),
            "slack": bool(os.getenv("SLACK_WEBHOOK_URL")), "digest": digest_targets(), "mail": mail_method(),
            "auto_draft_blocked": drafts_blocked(c), "profile_template": profile_is_template(c),
            "sheet_ok": can_edit_sheets()}

# ---------- "About you" written by the AI from your organisation's website ----------

ORG_PAGES = re.compile(r"about|program|programme|course|curricul|learn|school|what-we-do|our-story|mission|"
                       r"impact|students?|model|approach|hire|hiring|partner|placement|recruit", re.I)

def read_org_site(domain, most=7):
    """Visible text of the organisation's home page and its about / programme / hiring pages (robots.txt honoured)."""
    out = []
    with httpx.Client(headers={"User-Agent": contacts.UA}) as h:
        site = contacts.Site(h, domain, max_pages=most, delay=0.3)
        home = site.get(f"https://{domain}/")
        if not home: raise HTTPException(400, f"Couldn't open https://{domain}. Check the website address.")
        out.append((home[0], contacts.visible_text(home[1])))
        queue = []
        for m in re.finditer(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', home[1], re.I | re.S):
            url = contacts.urljoin(home[0], m.group(1)).split("?")[0].rstrip("/")
            if (url.startswith("http") and contacts.domain_of(url) == site.domain and
                    ORG_PAGES.search(m.group(1) + " " + re.sub(r"<[^>]+>", " ", m.group(2)))):
                queue.append(url)
        for url in list(dict.fromkeys(queue))[:most - 1]:
            page = site.get(url)
            if page: out.append((page[0], contacts.visible_text(page[1])))
    return out

@app.post("/api/profile/write")
def profile_write(body: dict):
    """Writes Settings → About you with the AI, from the organisation's own website, and saves it."""
    vals = {k: str(body.get(k) or "").strip()[:300] for k in ("website", "name", "role", "org", "phone", "extra")}
    domain = contacts.domain_of(vals["website"])
    if not domain: raise HTTPException(422, "Add your organisation's website, e.g. navgurukul.org.")
    if not vals["name"] or not vals["role"]: raise HTTPException(422, "Add your name and role.")
    pages = read_org_site(domain)
    text = "\n\n".join(f"[{url}]\n{t[:3000]}" for url, t in pages)[:16000]
    org = vals["org"] or (row("select name from companies where domain=?", (domain,)) or {}).get("name") or domain.split(".")[0].title()
    try:
        profile = writer.write_profile(text, vals["name"], vals["role"], org, vals["phone"], vals["extra"])
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from e
    current = cfg(); current["profile"] = profile
    set_setting("config", json.dumps(current))
    return {"profile": profile, "pages": [u for u, _ in pages]}

@app.get("/api/summary")
def summary():
    """The numbers on the home page."""
    c = cfg()
    by_stage = {r["stage"]: int(r["n"]) for r in rows("select stage, count(*) as n from jobs group by stage")}
    fits = sum(1 for r in rows("select region, exp_min, city from jobs where stage='Found'")
               if digest.fits(r, c["digest_max_experience"], c["digest_cities"]))
    one = lambda sql: int((row(sql) or {}).get("n") or 0)
    return {"total": sum(by_stage.values()), "stages": by_stage, "fits": fits,
            "drafts": one("select count(*) as n from jobs where coalesce(gmail_draft,'')<>'' and stage in ('Found','Shortlisted')"),
            "companies": one("select count(*) as n from companies"), "people": one("select count(*) as n from people"),
            "emails_sent": one("select count(*) as n from outreach"),
            "follow_ups": follow_ups_count(c),
            "gmail_replies": can_see_replies(),
            "last_scout": setting("last_scout") or "", "last_digest": setting("last_digest") or "",
            "digest_to": digest_email(), "auto_draft": bool(c.get("auto_draft")) and not drafts_blocked(c)}

@app.get("/api/jobs")
def jobs():
    found = rows("""select id,title,company,url,source,stage,contact,contact_name,draft,location,
                    domain,contacts,mode,note,salary,posted,job_type,level,category,exp_min,experience,region,
                    city,notified,gmail_draft,bounced,followed_up from jobs
                    order by coalesce(nullif(posted,''), substr(cast(created as text),1,10)) desc, created desc""")
    sent_on, days = emailed_on(), cfg().get("follow_up_days", 5)
    out = []
    for r in found:
        d = dict(r); d["contacts"] = json.loads(d["contacts"] or "[]")
        d["emailed_on"] = sent_on.get(d["id"], "")
        d["follow_up"] = follow_up_due(d, d["emailed_on"], days)
        out.append(d)
    return out

@app.get("/api/jobs/export.csv")
def export_jobs():
    cols = ("id", "title", "company", "location", "city", "region", "salary", "experience", "posted", "job_type", "level", "category",
            "url", "source", "stage", "domain", "contact", "contact_name", "mode", "draft", "created")
    found = rows(f"select {','.join(cols)} from jobs order by created desc")
    output = io.StringIO(newline="")
    w = csv.writer(output); w.writerow(cols)
    for r in found:
        values = ["" if r[k] is None else str(r[k]) for k in cols]
        w.writerow(["'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in values])
    return Response(output.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="opportunity-scout.csv"'})

@app.get("/api/jobs/{jid}")
def job_details(jid: str):
    j = job(jid)
    return {**j, "company_book": company_summary(j["domain"])}

@app.post("/api/jobs/bulk-stage")
def bulk_stage(body: dict):
    ids, stage = body.get("ids"), body.get("stage")
    if not isinstance(ids, list) or not ids or not all(isinstance(jid, str) and jid for jid in ids):
        raise HTTPException(422, "Select at least one valid job.")
    if stage not in STAGES:
        raise HTTPException(422, f"Stage must be one of: {', '.join(STAGES)}.")
    ids = list(dict.fromkeys(ids))
    ph = ",".join("?" for _ in ids)
    with db() as conn:
        if len(conn.execute(f"select id from jobs where id in ({ph})", ids).fetchall()) != len(ids):
            raise HTTPException(404, "One or more selected jobs were not found.")
        conn.execute(f"update jobs set stage=? where id in ({ph})", [stage, *ids])
        for j in conn.execute(f"select * from jobs where id in ({ph})", ids).fetchall():
            if stage in STAGE_TO_STATUS and j["contact"]: log_outreach(conn, dict(j), "marked emailed")
            advance_company(conn, j["domain"], stage)
    return {"updated": len(ids), "stage": stage}

@app.post("/api/scout")
def run_scout(): return scout()

@app.post("/api/slack/check")
def slack_check():
    """Checks the saved Slack token (the 'Check Slack' button) without posting anything."""
    tok = os.getenv("SLACK_TOKEN", "").strip()
    if not tok:
        if os.getenv("SLACK_WEBHOOK_URL"): return {"ok": True, "webhook": True}
        raise HTTPException(400, "Paste a Slack token (or webhook address) under Keys and connections first.")
    res = digest.check_token(tok)
    res["channel"] = os.getenv("SLACK_CHANNEL", "")
    res["expires"] = tok.startswith("xoxe")
    return res

@app.post("/api/digest/send")
@app.post("/api/slack/digest")
def digest_now(request: Request):
    """Sends the digest now (the 'Send digest now' button)."""
    if not digest_targets(): raise HTTPException(400, "Add your email under Settings → “Send the daily digest to”, and click Save.")
    if "email" in digest_targets() and digest_targets() == ["email"] and not mail_method():
        raise HTTPException(400, "Connect Gmail first (or add a Resend key or mail server) so the app can send email.")
    try:
        return send_digest(0, public_url(request))
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from e

@app.get("/api/sources/check")
def check_sources():
    """Tests every job site live (even switched-off ones) and the company boards in Settings,
    so you can see which ones return recent, usable jobs. Saves nothing."""
    c = cfg()
    report = []
    for name, res in fetch_all(c, only_enabled=False).items():
        jobs = res["jobs"]
        mine = [j for j in jobs if wanted(j, c)]
        dated = sorted((j for j in jobs if j["posted"]), key=lambda j: j["posted"], reverse=True)
        pct = lambda key: round(100 * sum(1 for j in jobs if j.get(key)) / len(jobs)) if jobs else 0
        samples = sorted(mine or jobs, key=lambda j: j["posted"] or "", reverse=True)[:5]
        label, site, about = sources.ABOUT.get(name, (name, "", "Company careers board"))
        needs_key = name == "adzuna" and not (os.getenv("ADZUNA_APP_ID") and os.getenv("ADZUNA_APP_KEY"))
        report.append({
            "name": name, "label": label, "site": site, "about": about,
            "enabled": c["sources"].get(name, True) if name in sources.AGGREGATORS else True,
            "needs_key": needs_key, "errors": res["errors"][:3],
            "fetched": len(jobs), "matching": len(mine), "newest": dated[0]["posted"] if dated else "",
            "with_salary": pct("salary"), "with_date": pct("posted"), "with_description": pct("description"),
            "with_experience": pct("exp_min"),
            "samples": [{k: j.get(k, "") for k in ("title", "company", "location", "salary", "posted",
                                                    "experience", "job_type", "level", "url")} for j in samples],
        })
    return {"max_age_days": c.get("max_age_days", 30), "roles": c["roles"], "locations": c["locations"],
            "sources": report}

@app.get("/api/config")
def get_cfg(): return cfg()

@app.post("/api/config")
def set_cfg(body: dict):
    current = cfg()
    for k, v in body.items():
        if k in LIST_KEYS:
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise HTTPException(422, f"{k} must be a list of text lines.")
            current[k] = [x.strip() for x in v if x.strip()]
        elif k in TEXT_KEYS:
            if not isinstance(v, str): raise HTTPException(422, f"{k} must be text.")
            current[k] = v
        elif k == "max_age_days":
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 365:
                raise HTTPException(422, "max_age_days must be a whole number from 0 to 365.")
            current[k] = v
        elif k == "follow_up_days":
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 60:
                raise HTTPException(422, "follow_up_days must be a whole number from 0 to 60.")
            current[k] = v
        elif k in ("auto_draft", "sheet_only_fits"):
            if not isinstance(v, bool): raise HTTPException(422, f"{k} must be true or false.")
            current[k] = v
        elif k == "auto_draft_max":
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 25:
                raise HTTPException(422, "auto_draft_max must be a whole number from 0 to 25.")
            current[k] = v
        elif k == "digest_email":
            addrs = [a.strip() for a in str(v if isinstance(v, str) else "").split(",") if a.strip()]
            bad = [a for a in addrs if not contacts.EMAIL_RE.fullmatch(a)]
            if not isinstance(v, str) or bad:
                raise HTTPException(422, f"“{', '.join(bad) or v}” doesn't look like an email address.")
            current[k] = ", ".join(addrs)
        elif k in ("digest_max_experience", "digest_size"):
            if not isinstance(v, int) or isinstance(v, bool) or not (0 <= v <= 30 if k == "digest_max_experience" else 1 <= v <= 24):
                raise HTTPException(422, f"{k} must be a whole number ({'0 to 30' if k == 'digest_max_experience' else '1 to 24'}).")
            current[k] = v
        elif k == "max_experience":
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 30):
                raise HTTPException(422, "max_experience must be empty or a whole number from 0 to 30.")
            current[k] = v
        elif k == "default_mode":
            if v not in writer.MODES: raise HTTPException(422, f"default_mode must be one of: {', '.join(writer.MODES)}.")
            current[k] = v
        elif k == "sources":
            if not isinstance(v, dict): raise HTTPException(422, "sources must be an object.")
            current[k] = {n: bool(v.get(n, current[k].get(n, False))) for n in sources.AGGREGATORS}
        elif k == "attachments":
            if not isinstance(v, dict) or not all(isinstance(x, list) for x in v.values()):
                raise HTTPException(422, "attachments must map a mode to a list of file paths.")
            current[k] = {m: [str(x).strip() for x in v.get(m, current[k].get(m, [])) if str(x).strip()]
                          for m in writer.MODES}
        else:
            raise HTTPException(422, f"Unknown setting: {k}")
    bad = [b for b in current["boards"] if ":" not in b or b.split(":")[0].strip().lower() not in sources.BOARDS]
    if bad:
        raise HTTPException(422, f"Board lines look like 'greenhouse:razorpay'. Types: {', '.join(sources.BOARDS)}. "
                                 f"Check: {', '.join(bad)}")
    set_setting("config", json.dumps(current))
    return current

@app.post("/api/jobs/{jid}")
def patch(jid: str, body: dict):
    job(jid)
    changes = {k: v for k, v in body.items() if k in EDITABLE and isinstance(v, str)}
    if "stage" in changes and changes["stage"] not in STAGES: raise HTTPException(422, "Unknown stage.")
    if "mode" in changes and changes["mode"] not in writer.MODES: raise HTTPException(422, "Unknown mode.")
    if "domain" in changes: changes["domain"] = contacts.domain_of(changes["domain"])
    update(jid, **changes)
    j = job(jid)
    if changes.get("stage") in STAGE_TO_STATUS:
        with db() as c:
            if j["contact"]: log_outreach(c, j, "marked emailed")
            advance_company(c, j["domain"], changes["stage"])
    return j

@app.post("/api/jobs/{jid}/find-contact")
def find_contact(jid: str, body: Optional[dict] = None):
    return lookup_contacts(jid, refresh=bool((body or {}).get("refresh")))

@app.post("/api/jobs/{jid}/draft")
def draft(jid: str, body: Optional[dict] = None):
    j, c = job(jid), cfg()
    mode = (body or {}).get("mode") or j["mode"] or c["default_mode"]
    about = ""
    if j["domain"]:
        saved = row("select data from companies where domain=?", (j["domain"],))
        about = json.loads(saved["data"]).get("about", "") if saved else ""
    try:
        text = writer.write(j, mode, c["profile"], c[f"pitch_{mode}"], about=about,
                            contact_name=j["contact_name"], style_sample=c["style_sample"], note=j["note"])
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from e
    update(jid, draft=text, mode=mode); return {"draft": text, "mode": mode}

def save_gmail_draft(j):
    """Puts the job's email in Gmail drafts (not sent). Returns (subject, number of attachments).
    Keeps the draft's Gmail id, so check_gmail_drafts() can tell when you've sent it. Saving the same job again
    replaces its draft in Gmail instead of adding a second one."""
    subject, body = split_draft(j["draft"], f"{j['title']} at {j['company']}")
    files = cfg()["attachments"].get(j["mode"] or "placement", [])
    m = build_message(j["contact"], subject, body, files)
    message = {"message": {"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}}
    try:
        drafts = gmail().users().drafts()
        saved = None
        if j.get("gmail_draft_id"):
            try:
                saved = drafts.update(userId="me", id=j["gmail_draft_id"], body=message).execute()
            except Exception as e:
                if getattr(getattr(e, "resp", None), "status", None) != 404: raise
                saved = None   # sent or deleted since: make a new one
        if saved is None:
            saved = drafts.create(userId="me", body=message).execute()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, gmail_problem(e) or f"Gmail said: {e}"[:300]) from e
    thread = ((saved or {}).get("message") or {}).get("threadId") or ""
    with db() as c:
        c.execute("update jobs set gmail_draft=?, gmail_draft_id=?, gmail_thread_id=? where id=?",
                  (now(), (saved or {}).get("id") or "", thread, j["id"]))
    return subject, len(files)

def gmail_draft_ids(service):
    """The ids of every draft now in your Gmail drafts."""
    ids, token = set(), None
    while True:
        res = service.users().drafts().list(userId="me", maxResults=500, **({"pageToken": token} if token else {})).execute()
        ids |= {d["id"] for d in res.get("drafts", []) if d.get("id")}
        token = res.get("nextPageToken")
        if not token: return ids

def check_gmail_drafts():
    """Moves each job whose Gmail draft has left your drafts (you sent it) to Emailed, and records the email.
    Only drafts the app saved, with their Gmail id, are checked. Gmail shows a deleted draft the same way as a
    sent one, so if you deleted a draft instead of sending it, move the job back by hand."""
    waiting = rows("""select id from jobs where coalesce(gmail_draft_id,'')<>''
                      and stage in ('Found','Shortlisted')""")
    if not waiting or not load_token(): return {"checked": 0, "sent": 0}
    try:
        still_there = gmail_draft_ids(gmail(interactive=False))
    except HTTPException:
        raise
    except Exception as e:
        raise RuntimeError(gmail_problem(e) or f"Gmail said: {e}"[:300]) from e
    sent = 0
    for w in waiting:
        j = job(w["id"])
        if j["gmail_draft_id"] in still_there: continue
        subject, _ = split_draft(j["draft"] or "", f"{j['title']} at {j['company']}")
        update(j["id"], stage="Emailed")
        with db() as c: log_outreach(c, job(j["id"]), "sent from Gmail", subject)
        sent += 1
    return {"checked": len(waiting), "sent": sent}

def can_edit_sheets():
    """True when the Google sign-in includes permission to add rows to Google Sheets."""
    try: return SHEETS in (json.loads(load_token() or "{}").get("scopes") or [])
    except ValueError: return False

def can_see_replies():
    """True when the Gmail sign-in includes permission to see who wrote in a thread."""
    try: scopes = json.loads(load_token() or "{}").get("scopes") or []
    except ValueError: return False
    return GMAIL_METADATA in scopes

BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")
REPLY_CHECK_DAYS, REPLY_CHECK_MAX = 60, 100

def check_gmail_replies():
    """For emails sent from the app's Gmail drafts in the last 60 days: if someone wrote back in the same Gmail
    thread, the job moves to Replied. If the mail system said it couldn't deliver it, the job and the address are
    marked bounced. Reads only the sender, date and labels of each message, never what it says."""
    if not load_token(): return {"replied": 0, "bounced": 0}
    if not can_see_replies(): return {"replied": 0, "bounced": 0, "needs_reconnect": True}
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - REPLY_CHECK_DAYS * 86400))
    emailed = rows("""select j.id, j.gmail_thread_id from jobs j where j.stage='Emailed'
                      and coalesce(j.gmail_thread_id,'')<>'' and coalesce(j.bounced,'')=''
                      and exists (select 1 from outreach o where o.job_id=j.id and o.sent>=?)""", (since,))
    if not emailed: return {"replied": 0, "bounced": 0}
    service = gmail(interactive=False)
    replied = bounced = 0
    for e in emailed[:REPLY_CHECK_MAX]:
        try:
            thread = service.users().threads().get(userId="me", id=e["gmail_thread_id"], format="metadata",
                                                   metadataHeaders=["From"]).execute()
        except Exception as err:
            status = getattr(getattr(err, "resp", None), "status", None)
            if status == 404: continue           # thread deleted
            if status == 403: return {"replied": replied, "bounced": bounced, "needs_reconnect": True}
            raise RuntimeError(gmail_problem(err) or f"Gmail said: {err}"[:300]) from err
        theirs = []
        for m in thread.get("messages", []):
            labels = set(m.get("labelIds") or [])
            if labels & {"SENT", "DRAFT"}: continue
            sender = next((h.get("value", "") for h in (m.get("payload") or {}).get("headers", [])
                           if h.get("name", "").lower() == "from"), "").lower()
            theirs.append(sender)
        if not theirs: continue
        j = job(e["id"])
        if all(any(b in s for b in BOUNCE_SENDERS) for s in theirs):
            with db() as c:
                c.execute("update jobs set bounced=? where id=?", (now(), j["id"]))
                c.execute("update people set status='Bounced' where email=?", ((j["contact"] or "").lower(),))
            bounced += 1
        else:
            update(j["id"], stage="Replied")
            with db() as c: advance_company(c, j["domain"], "Replied")
            replied += 1
    return {"replied": replied, "bounced": bounced}

def follow_ups_count(c):
    sent_on = emailed_on()
    return sum(1 for r in rows("select id,stage,bounced,followed_up from jobs where stage='Emailed'")
               if follow_up_due(r, sent_on.get(r["id"], ""), c.get("follow_up_days", 5)))

def emailed_on():
    """{job id: the date of the first email sent for it}."""
    out = {}
    for r in rows("select job_id, min(sent) as first from outreach group by job_id"):
        out[r["job_id"]] = (r["first"] or "")[:10]
    return out

def follow_up_due(j, first_sent, days):
    """An email sent `days` or more ago with no reply, no bounce and no follow-up yet."""
    if not days or j.get("stage") != "Emailed" or j.get("bounced") or j.get("followed_up") or not first_sent: return False
    return first_sent <= time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))

@app.post("/api/jobs/{jid}/followed-up")
def followed_up(jid: str):
    """You sent a follow-up (or decided not to): stop showing Follow up for this job."""
    job(jid)
    with db() as c: c.execute("update jobs set followed_up=? where id=?", (now(), jid))
    return job(jid)

@app.post("/api/jobs/{jid}/gmail")
def to_gmail(jid: str):
    j = job(jid)
    if not j["contact"] or not j["draft"]: raise HTTPException(400, "Add a contact email and a draft first.")
    subject, files = save_gmail_draft(j)
    # A draft isn't an email sent: the job waits in "To email" until check_gmail_drafts() sees you sent it.
    if j["stage"] == "Found": update(jid, stage="Shortlisted")
    return {"ok": True, "attachments": files}

@app.post("/api/gmail/check-drafts")
def check_drafts():
    """Called when the page opens: moves jobs whose Gmail draft you've sent to Emailed, then notices replies
    and bounces."""
    out = {"checked": 0, "sent": 0}
    for check in (check_gmail_drafts, check_gmail_replies):
        try:
            out.update(check())
        except HTTPException as e:
            out["error"] = str(e.detail); break
        except Exception as e:
            out["error"] = str(e)[:300]; break
    return out

# ---------- company directory routes ----------

def _people_by_domain():
    out = {}
    for p in rows("select * from people order by score desc"):
        out.setdefault(p["domain"], []).append(p)
    return out

@app.get("/api/companies")
def list_companies():
    people = _people_by_domain()
    jobs_at = {}
    for r in rows("select domain, count(*) as n from jobs where coalesce(domain,'')<>'' group by domain"):
        jobs_at[r["domain"]] = int(r["n"])
    sent = {}
    for r in rows("select domain, count(*) as n from outreach group by domain"):
        sent[r["domain"]] = int(r["n"])
    out = []
    for c in rows("select domain,name,about,cities,status,notes,first_seen,last_contacted from companies"):
        ps = people.get(c["domain"], [])
        out.append({**c, "status": c["status"] or "New", "people": len(ps),
                    "best": ps[0]["email"] if ps else "", "jobs": jobs_at.get(c["domain"], 0),
                    "emails_sent": sent.get(c["domain"], 0)})
    # Live conversations first, then partners, then everyone contacted, then new; "Not interested" last.
    # Within each, the most recently contacted first, then by name.
    order = {"In conversation": 0, "Partner": 1, "Contacted": 2, "New": 3, "Not interested": 4}
    out.sort(key=lambda x: (x["name"] or x["domain"]).lower())
    out.sort(key=lambda x: x["last_contacted"] or "", reverse=True)
    out.sort(key=lambda x: order.get(x["status"], 3))
    return {"statuses": COMPANY_STATUSES, "companies": out}

@app.get("/api/companies/export.csv")
def export_companies():
    """One row per person, with their company's details. Companies with nobody saved get one row."""
    cols = ("company", "domain", "status", "cities", "email", "name", "title", "found_where", "person_status",
            "last_emailed", "company_last_contacted", "notes")
    people = _people_by_domain()
    output = io.StringIO(newline="")
    w = csv.writer(output); w.writerow(cols)
    for c in rows("select * from companies order by name"):
        for p in people.get(c["domain"]) or [{}]:
            values = [c["name"], c["domain"], c["status"] or "New", c["cities"], p.get("email"), p.get("name"),
                      p.get("title"), p.get("source"), p.get("status"), p.get("last_emailed"), c["last_contacted"], c["notes"]]
            values = ["" if v is None else str(v) for v in values]
            w.writerow(["'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in values])
    return Response(output.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="companies.csv"'})

@app.get("/api/companies/{domain}")
def company_details(domain: str):
    c = row("select domain,name,about,cities,status,notes,first_seen,last_contacted from companies where domain=?", (domain,))
    if not c: raise HTTPException(404, "Company not found")
    return {**c, "status": c["status"] or "New",
            "people": rows("select email,name,title,kind,score,source,status,first_seen,last_emailed from people "
                           "where domain=? order by score desc", (domain,)),
            "jobs": rows("select id,title,stage,city,posted,url from jobs where domain=? order by created desc", (domain,)),
            "outreach": rows("select email,job_title,subject,how,sent from outreach where domain=? order by sent desc", (domain,))}

@app.post("/api/companies/{domain}")
def edit_company(domain: str, body: dict):
    if not row("select 1 from companies where domain=?", (domain,)): raise HTTPException(404, "Company not found")
    changes = {}
    if "status" in body:
        if body["status"] not in COMPANY_STATUSES: raise HTTPException(422, "Unknown status.")
        changes["status"] = body["status"]
    for k in ("notes", "name"):
        if k in body:
            if not isinstance(body[k], str) or len(body[k]) > 5000: raise HTTPException(422, f"{k} must be text.")
            changes[k] = body[k].strip()
    with db() as c:
        for k, v in changes.items(): c.execute(f"update companies set {k}=? where domain=?", (v, domain))
    return company_details(domain)

@app.get("/api/boards/suggested")
def suggested_boards(): return {"boards": sources.SUGGESTED_BOARDS}

@app.post("/api/boards/find")
def boards_find(body: dict):
    """Settings → Find their boards: one website per line (up to 15). Boards that answer are returned, with how
    many jobs they have now; nothing is saved until you save Settings."""
    sites = [s.strip() for s in re.split(r"[\n,]+", str(body.get("websites") or "")) if s.strip()]
    if not sites: raise HTTPException(422, "Add at least one company website.")
    if len(sites) > 15: raise HTTPException(422, "Up to 15 websites at a time.")
    with httpx.Client(timeout=20, headers=sources.UA) as h:
        def one(site):
            boards = []
            for b in find_boards(h, site):
                n = check_board(h, b)
                if n is not None: boards.append({"board": b, "jobs": n})
            return {"website": site, "boards": boards}
        with ThreadPoolExecutor(max_workers=5) as pool:
            return {"results": list(pool.map(one, sites))}

@app.post("/api/companies/{domain}/email")
def company_email(domain: str):
    """Start an email to a company that has no job you're answering (Companies → Write email). It becomes an
    entry under "To email", so finding contacts, writing, Gmail drafts, replies and follow-ups all work as for a job."""
    co = row("select domain,name,about,status from companies where domain=?", (domain,))
    if not co: raise HTTPException(404, "Company not found")
    if co["status"] == "Not interested":
        raise HTTPException(409, "This company is marked Not interested. Change its status first.")
    jid = "co-" + re.sub(r"[^A-Za-z0-9_.-]+", "-", domain)
    best = row("""select email,name from people where domain=? and coalesce(status,'')<>'Bounced'
                  order by score desc, email""", (domain,)) or {}
    name = co["name"] or domain
    with db() as c:
        if not c.execute("select 1 from jobs where id=?", (jid,)).fetchone():
            c.execute("""insert into jobs(id,title,company,url,source,description,domain,website,mode,stage,
                                          contact,contact_name,notified)
                         values(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (jid, f"Partnership with {name}", name, f"https://{domain}", writer.COMPANY_SOURCE,
                       co["about"] or "", domain, f"https://{domain}", "collaboration", "Shortlisted",
                       best.get("email") or "", best.get("name") or "", now()))
        else:   # writing to them again: bring it back to "To email" if you'd closed it
            c.execute("update jobs set stage='Shortlisted' where id=? and stage in ('Found','Closed')", (jid,))
    return job(jid)

@app.post("/api/companies/{domain}/people")
def add_person(domain: str, body: dict):
    """Add someone you know at a company (from LinkedIn, a referral, an event…). They're offered for every job there."""
    email = contacts.usable(str(body.get("email") or ""))
    if not email: raise HTTPException(422, "That doesn't look like an email address.")
    name, title = str(body.get("name") or "")[:200].strip(), str(body.get("title") or "")[:200].strip()
    with db() as c:
        remember_company(c, domain, str(body.get("company") or ""))
        remember_people(c, domain, [{"email": email, "name": name, "title": title, "kind": "added by you",
                                     "score": 92, "where": "added by you"}])
    return company_details(domain)
