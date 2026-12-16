"""Opportunity Scout: finds roles on public job APIs, finds who to email, drafts personal outreach,
and saves it to Gmail drafts for you to review and send."""
import os, json, base64, sqlite3, csv, io, mimetypes, hmac, hashlib, time, asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, RedirectResponse, JSONResponse, PlainTextResponse, HTMLResponse

import sources, contacts, writer, digest

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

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
    "boards": [],        # "greenhouse:razorpay", "lever:cred", "ashby:...", "workable:...", ...
    "greenhouse": [],    # older settings, still read
    "lever": [],
    "default_mode": "placement",
    "max_age_days": 30,  # skip posts older than this (0 = keep all)
    "max_experience": None,  # skip posts asking for more years than this (None = keep all)
    "digest_max_experience": 1,  # Slack digest: jobs asking for at most this many years (or not saying)
    "digest_size": 15,           # Slack digest: most jobs in one message
    "digest_cities": [],         # Slack digest: only office jobs in these cities (empty = all of India)
    "profile": ("I'm [Your name], [your role] at NavGurukul Foundation, a non-profit that trains young people "
                "from underserved communities as software engineers through a free, residential programme. "
                "Our students build real projects in [React / Node / Python].\n"
                "Sign off with: [Your name], [Title], NavGurukul Foundation, [phone]"),
    "pitch_placement": ("We can share 3 to 5 student profiles matched to the role, with GitHub links. "
                        "[There's no placement fee.]"),
    "pitch_collaboration": ("We're looking for hiring partners: companies who interview our graduates each "
                            "cohort, and can offer internships or a guest session for students."),
    "style_sample": "",
    "attachments": {"placement": [], "collaboration": []},
}
LIST_KEYS = ("roles", "locations", "boards", "greenhouse", "lever", "digest_cities")
TEXT_KEYS = ("profile", "pitch_placement", "pitch_collaboration", "style_sample")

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
                    "region", "notified", "city"):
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
        # Settings, keys pasted in the page, and the Gmail sign-in. Online there's no other safe place for them.
        c.execute("create table if not exists settings(key text primary key, value text)")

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
                tasks[b] = runner(b, lambda get, f=f, slug=slug.strip(): f(get, slug))
        with ThreadPoolExecutor(6) as pool:
            futures = {name: pool.submit(t) for name, t in tasks.items()}
        for name, fut in futures.items():
            out[name] = fut.result()
    return out

def wanted(j, c):
    return (sources.role_match(j["title"], [r.lower() for r in c["roles"]])
            and sources.location_match(j["location"], c["locations"])
            and sources.recent(j.get("posted", ""), c.get("max_age_days", 30))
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
    return {"added": added, "by_source": report}

# ---------- slack digest ----------

def send_digest(added=0, app_url=""):
    """Posts the jobs not sent to Slack before that are in (or open to) India and fit freshers, after looking
    up who to email at each. Marks them sent. Jobs over the size limit wait for the next run."""
    hook = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if not hook: return {"sent": 0, "skipped": "SLACK_WEBHOOK_URL is not set"}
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

    digest.post(hook, digest.message(picked, added, len(fit), app_url))
    if picked:
        stamp = time.strftime("%Y-%m-%d %H:%M")
        with db() as conn:
            for j in picked: conn.execute("update jobs set notified=? where id=?", (stamp, j["id"]))
    return {"sent": len(picked), "waiting": len(fit) - len(picked)}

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
            c.execute("""insert into companies(domain,data,updated) values(?,?,current_timestamp)
                         on conflict(domain) do update set data=excluded.data, updated=excluded.updated""",
                      (res["domain"], json.dumps({**res, "contacts": site_only})))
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
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.compose"]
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

def gmail():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google.auth.exceptions import RefreshError
    from googleapiclient.discovery import build
    saved = load_token()
    cr = Credentials.from_authorized_user_info(json.loads(saved), GMAIL_SCOPES) if saved else None
    if cr and cr.expired and cr.refresh_token:
        try:
            cr.refresh(Request()); save_token(cr.to_json())
        except RefreshError:
            cr = None   # access was removed or expired: sign in again below
    if not cr or not cr.valid:
        cred = HERE / "credentials.json"
        if not HOSTED and cred.exists():
            from google_auth_oauthlib.flow import InstalledAppFlow
            cr = InstalledAppFlow.from_client_secrets_file(str(cred), GMAIL_SCOPES).run_local_server(port=0)
            save_token(cr.to_json())
        elif web_client():
            raise HTTPException(400, "Gmail isn't connected, or its sign-in expired. Click Connect Gmail "
                                     "(Getting started or Settings), then try again.")
        else:
            raise HTTPException(400, "Gmail isn't set up. See the README: add GOOGLE_CLIENT_ID and "
                                     "GOOGLE_CLIENT_SECRET online, or credentials.json on your computer.")
    return build("gmail", "v1", credentials=cr)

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
    try:
        result["slack"] = send_digest(result["added"], public_url(request))
    except Exception as e:
        print("slack digest failed:", type(e).__name__, e)
        result["slack"] = {"sent": 0, "error": f"{type(e).__name__}: {e}"[:300]}
    return result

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
    ("SLACK_WEBHOOK_URL", "Slack webhook address", "Slack digest", True, "https://api.slack.com/messaging/webhooks",
     "After each scheduled search, new India / fresher jobs are posted to the Slack channel this address belongs to."),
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
             "set": bool(os.getenv(n)), "value": masked(n, sec)} for n, l, g, sec, link, h in KEYS]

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
        elif value:
            set_key(str(env), name, value, quote_mode="always")
        else:
            unset_key(str(env), name, quote_mode="always")
        if value: os.environ[name] = value
        else: os.environ.pop(name, None)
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
            "slack": bool(os.getenv("SLACK_WEBHOOK_URL"))}

@app.get("/api/jobs")
def jobs():
    found = rows("""select id,title,company,url,source,stage,contact,contact_name,draft,location,
                    domain,contacts,mode,note,salary,posted,job_type,level,category,exp_min,experience,region,
                    city,notified from jobs
                    order by coalesce(nullif(posted,''), substr(cast(created as text),1,10)) desc, created desc""")
    out = []
    for r in found:
        d = dict(r); d["contacts"] = json.loads(d["contacts"] or "[]"); out.append(d)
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
def job_details(jid: str): return job(jid)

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
    return {"updated": len(ids), "stage": stage}

@app.post("/api/scout")
def run_scout(): return scout()

@app.post("/api/slack/digest")
def slack_digest_now(request: Request):
    """Sends the Slack digest now (the 'Send to Slack now' button)."""
    if not os.getenv("SLACK_WEBHOOK_URL"): raise HTTPException(400, "Add the Slack webhook address in Settings first.")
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
        elif k in ("digest_max_experience", "digest_size"):
            if not isinstance(v, int) or isinstance(v, bool) or not (0 <= v <= 30 if k == "digest_max_experience" else 1 <= v <= 24):
                raise HTTPException(422, f"{k} must be a whole number ({'0 to 30' if k == 'digest_max_experience' else '1 to 24'}).")
            current[k] = v
        elif k == "max_experience":
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 30):
                raise HTTPException(422, "max_experience must be empty or a whole number from 0 to 30.")
            current[k] = v
        elif k == "default_mode":
            if v not in writer.MODES: raise HTTPException(422, "default_mode must be placement or collaboration.")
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
    update(jid, **changes); return job(jid)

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

@app.post("/api/jobs/{jid}/gmail")
def to_gmail(jid: str):
    j = job(jid)
    if not j["contact"] or not j["draft"]: raise HTTPException(400, "Add a contact email and a draft first.")
    subject, body = split_draft(j["draft"], f"{j['title']} at {j['company']}")
    files = cfg()["attachments"].get(j["mode"] or "placement", [])
    m = build_message(j["contact"], subject, body, files)
    gmail().users().drafts().create(userId="me", body={"message": {"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}}).execute()
    update(jid, stage="Emailed"); return {"ok": True, "attachments": len(files)}
