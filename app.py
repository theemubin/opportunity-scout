"""Opportunity Scout: finds roles on public job APIs, finds who to email, drafts personal outreach,
and saves it to Gmail drafts for you to review and send."""
import os, json, base64, sqlite3, csv, io, mimetypes
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

import sources, contacts, writer

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
DB, CFG = str(HERE / "scout.db"), HERE / "config.json"
STAGES = ("Found", "Shortlisted", "Emailed", "Replied", "Interview", "Closed")

@asynccontextmanager
async def lifespan(app):
    """Re-scouts on a timer while the app runs. Set SCOUT_EVERY_HOURS=0 to turn it off."""
    hours = float(os.getenv("SCOUT_EVERY_HOURS", "6"))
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
    "sources": {name: True for name in sources.AGGREGATORS},
    "boards": [],        # "greenhouse:razorpay", "lever:cred", "ashby:...", "workable:...", ...
    "greenhouse": [],    # older settings, still read
    "lever": [],
    "default_mode": "placement",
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
LIST_KEYS = ("roles", "locations", "boards", "greenhouse", "lever")
TEXT_KEYS = ("profile", "pitch_placement", "pitch_collaboration", "style_sample")

# ---------- storage ----------

def db():
    c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row; return c

def migrate():
    with db() as c:
        c.execute("""create table if not exists jobs(id text primary key, title text, company text,
          url text, source text, description text, stage text default 'Found',
          contact text default '', draft text default '', created timestamp default current_timestamp)""")
        have = {r["name"] for r in c.execute("pragma table_info(jobs)")}
        for col in ("location", "domain", "website", "contacts", "contact_name", "mode", "note"):
            if col not in have: c.execute(f"alter table jobs add column {col} text default ''")
        c.execute("""create table if not exists companies(domain text primary key, data text,
          updated timestamp default current_timestamp)""")
migrate()

def cfg():
    saved = json.loads(CFG.read_text()) if CFG.exists() else {}
    merged = {**DEFAULT_CFG, **saved}
    merged["sources"] = {**DEFAULT_CFG["sources"], **saved.get("sources", {})}
    merged["attachments"] = {**DEFAULT_CFG["attachments"], **saved.get("attachments", {})}
    return merged

def job(jid):
    r = db().execute("select * from jobs where id=?", (jid,)).fetchone()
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

def scout():
    c = cfg()
    roles, locations = [r.lower() for r in c["roles"]], c["locations"]
    report = {}
    with httpx.Client(timeout=30, headers=sources.UA, follow_redirects=True) as h:
        def get(url):
            try:
                r = h.get(url); r.raise_for_status(); return r.json()
            except Exception as e:
                print("fetch failed:", url.split("app_key")[0], e); return None

        tasks = {name: (lambda f=f: list(f(get, roles, locations)))
                 for name, f in sources.AGGREGATORS.items() if c["sources"].get(name, True)}
        for b in board_list(c):
            kind, slug = b.split(":", 1)
            if kind.strip().lower() in sources.BOARDS:
                f = sources.BOARDS[kind.strip().lower()]
                tasks[b] = lambda f=f, slug=slug.strip(): list(f(get, slug))
        with ThreadPoolExecutor(6) as pool:
            futures = {name: pool.submit(t) for name, t in tasks.items()}
        found = []
        for name, fut in futures.items():
            try: jobs = fut.result()
            except Exception as e: print("source failed:", name, e); jobs = []
            keep = [j for j in jobs if sources.role_match(j["title"], roles)
                    and sources.location_match(j["location"], locations)]
            report[name] = len(keep); found += keep

    added = 0
    with db() as conn:
        for j in found:
            if not j["title"]: continue
            dup = conn.execute("select 1 from jobs where id=? or (lower(company)=lower(?) and lower(title)=lower(?))",
                               (j["id"], j["company"], j["title"])).fetchone()
            if dup: continue
            conn.execute("""insert into jobs(id,title,company,url,source,description,location,website,mode)
                            values(?,?,?,?,?,?,?,?,?)""",
                         (j["id"], j["title"], j["company"], j["url"], j["source"], j["description"],
                          j["location"], j["website"], c["default_mode"]))
            added += 1
    return {"added": added, "by_source": report}

# ---------- contacts ----------

def lookup_contacts(jid, refresh=False):
    j = job(jid)
    with httpx.Client(headers={"User-Agent": contacts.UA}) as h:
        if not j["domain"]:
            j["domain"] = contacts.detect_domain(h, j)
        row = db().execute("select data from companies where domain=?", (j["domain"],)).fetchone() if j["domain"] else None
        old = json.loads(row["data"]) if row else None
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
            c.execute("insert or replace into companies(domain,data) values(?,?)",
                      (res["domain"], json.dumps({**res, "contacts": site_only})))
    best = res["contacts"][0] if res["contacts"] else {}
    changes = {"contacts": json.dumps(res["contacts"]), "domain": res["domain"]}
    if not j["contact"] and best:
        changes.update(contact=best["email"], contact_name=best.get("name", ""))
    update(jid, **changes)
    return {**res, "contact": changes.get("contact", j["contact"])}

# ---------- gmail ----------

def gmail():
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    scopes = ["https://www.googleapis.com/auth/gmail.compose"]
    tok, cred = HERE / "token.json", HERE / "credentials.json"
    cr = Credentials.from_authorized_user_file(str(tok), scopes) if tok.exists() else None
    if cr and cr.expired and cr.refresh_token:
        cr.refresh(Request()); tok.write_text(cr.to_json())
    if not cr or not cr.valid:
        if not cred.exists():
            raise HTTPException(400, "Gmail isn't set up: put your OAuth credentials.json next to app.py (see README).")
        cr = InstalledAppFlow.from_client_secrets_file(str(cred), scopes).run_local_server(port=0)
        tok.write_text(cr.to_json())
    return build("gmail", "v1", credentials=cr)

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


@app.get("/")
def index(): return FileResponse(HERE / "index.html")

@app.get("/api/status")
def status():
    return {"ai": writer.provider(), "hunter": bool(os.getenv("HUNTER_API_KEY")),
            "adzuna": bool(os.getenv("ADZUNA_APP_ID") and os.getenv("ADZUNA_APP_KEY")),
            "gmail": (HERE / "credentials.json").exists() or (HERE / "token.json").exists()}

@app.get("/api/jobs")
def jobs():
    rows = db().execute("""select id,title,company,url,source,stage,contact,contact_name,draft,location,
                           domain,contacts,mode,note from jobs order by created desc""")
    out = []
    for r in rows:
        d = dict(r); d["contacts"] = json.loads(d["contacts"] or "[]"); out.append(d)
    return out

@app.get("/api/jobs/export.csv")
def export_jobs():
    cols = ("id", "title", "company", "location", "url", "source", "stage", "domain", "contact",
            "contact_name", "mode", "draft", "created")
    rows = db().execute(f"select {','.join(cols)} from jobs order by created desc").fetchall()
    output = io.StringIO(newline="")
    w = csv.writer(output); w.writerow(cols)
    for row in rows:
        values = ["" if v is None else str(v) for v in row]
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
        elif k == "default_mode":
            if v not in writer.MODES: raise HTTPException(422, "default_mode must be placement or collaboration.")
            current[k] = v
        elif k == "sources":
            if not isinstance(v, dict): raise HTTPException(422, "sources must be an object.")
            current[k] = {n: bool(v.get(n, current[k].get(n, True))) for n in sources.AGGREGATORS}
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
    CFG.write_text(json.dumps(current, indent=2))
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
def find_contact(jid: str, body: dict | None = None):
    return lookup_contacts(jid, refresh=bool((body or {}).get("refresh")))

@app.post("/api/jobs/{jid}/draft")
def draft(jid: str, body: dict | None = None):
    j, c = job(jid), cfg()
    mode = (body or {}).get("mode") or j["mode"] or c["default_mode"]
    about = ""
    if j["domain"]:
        row = db().execute("select data from companies where domain=?", (j["domain"],)).fetchone()
        about = json.loads(row["data"]).get("about", "") if row else ""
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
