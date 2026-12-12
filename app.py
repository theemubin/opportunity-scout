"""Job Scout: finds roles on public job APIs, drafts outreach locally, saves Gmail drafts."""
import os, re, json, html, base64, sqlite3, csv, io
from email.mime.text import MIMEText
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from apscheduler.schedulers.background import BackgroundScheduler
from pathlib import Path

load_dotenv(Path(__file__).with_name(".env"))
DB, CFG = "scout.db", "config.json"
MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
STAGES = ("Found", "Shortlisted", "Emailed", "Replied", "Interview", "Closed")
app = FastAPI()

DEFAULT_CFG = {
    "roles": ["frontend", "backend", "full stack", "react", "node"],
    "greenhouse": [],  # board tokens, e.g. "razorpay" from boards.greenhouse.io/razorpay
    "lever": [],       # company slugs from jobs.lever.co/<slug>
    "profile": ("I am [Your name], [your role] at NavGurukul Foundation, a non-profit that trains "
                "young people from underserved communities as software engineers through a free, "
                "residential programme. Our students build real projects in [React / Node / Python]. "
                "Sign off with: [Your name], [Title], NavGurukul Foundation, [phone]."),
}

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c

with db() as c:
    c.execute("""create table if not exists jobs(id text primary key, title text, company text,
      url text, source text, description text, stage text default 'Found',
      contact text default '', draft text default '', created timestamp default current_timestamp)""")

def cfg():
    return {**DEFAULT_CFG, **json.load(open(CFG))} if os.path.exists(CFG) else DEFAULT_CFG

def clean(h): return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(h or "")))[:4000]

def scout():
    c, found = cfg(), []
    roles = [r.lower() for r in c["roles"]]
    with httpx.Client(timeout=30, headers={"User-Agent": "NavGurukul-JobScout"}) as h:
        def get(url):
            try: return h.get(url).json()
            except Exception as e: print("fetch failed:", url, e); return None
        for j in (get("https://himalayas.app/jobs/api?limit=100") or {}).get("jobs", []):
            found.append(("him-" + str(j.get("guid")), j.get("title"), j.get("companyName"),
                          j.get("applicationLink"), "Himalayas", clean(j.get("description"))))
        for role in roles:
            for j in (get(f"https://remotive.com/api/remote-jobs?search={role}&limit=50") or {}).get("jobs", []):
                found.append((f"rem-{j['id']}", j["title"], j["company_name"], j["url"], "Remotive", clean(j.get("description"))))
        for j in (get("https://www.arbeitnow.com/api/job-board-api") or {}).get("data", []):
            found.append(("arb-" + j["slug"], j["title"], j["company_name"], j["url"], "Arbeitnow", clean(j.get("description"))))
        for co in c["greenhouse"]:
            for j in (get(f"https://boards-api.greenhouse.io/v1/boards/{co}/jobs?content=true") or {}).get("jobs", []):
                found.append((f"gh-{j['id']}", j["title"], co, j["absolute_url"], "Greenhouse", clean(j.get("content"))))
        for co in c["lever"]:
            for j in get(f"https://api.lever.co/v0/postings/{co}?mode=json") or []:
                found.append((f"lv-{j['id']}", j["text"], co, j["hostedUrl"], "Lever", clean(j.get("descriptionPlain"))))
    new = [f for f in found if any(r in (f[1] or "").lower() for r in roles)]
    with db() as conn:
        before = conn.total_changes
        conn.executemany("insert or ignore into jobs(id,title,company,url,source,description) values(?,?,?,?,?,?)", new)
        return conn.total_changes - before

def job(jid):
    r = db().execute("select * from jobs where id=?", (jid,)).fetchone()
    if not r: raise HTTPException(404, "Job not found")
    return dict(r)

def update(jid, **kw):
    with db() as c:
        for k, v in kw.items(): c.execute(f"update jobs set {k}=? where id=?", (v, jid))

def gmail():
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    scopes = ["https://www.googleapis.com/auth/gmail.compose"]
    if os.path.exists("token.json"):
        cr = Credentials.from_authorized_user_file("token.json", scopes)
    else:
        cr = InstalledAppFlow.from_client_secrets_file("credentials.json", scopes).run_local_server(port=0)
        open("token.json", "w").write(cr.to_json())
    return build("gmail", "v1", credentials=cr)

@app.get("/")
def index(): return FileResponse("index.html")

@app.get("/api/jobs")
def jobs(): return [dict(r) for r in db().execute("select id,title,company,url,source,stage,contact,draft from jobs order by created desc")]

@app.get("/api/jobs/export.csv")
def export_jobs():
    rows = db().execute(
        "select id,title,company,url,source,stage,contact,draft,created from jobs order by created desc"
    ).fetchall()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("id", "title", "company", "url", "source", "stage", "contact", "draft", "created"))
    for row in rows:
        values = ["" if value is None else str(value) for value in row]
        writer.writerow([
            "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
            for value in values
        ])
    return Response(
        output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="job-scout-jobs.csv"'},
    )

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
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        found = conn.execute(f"select id from jobs where id in ({placeholders})", ids).fetchall()
        if len(found) != len(ids):
            raise HTTPException(404, "One or more selected jobs were not found.")
        conn.execute(f"update jobs set stage=? where id in ({placeholders})", [stage, *ids])
    return {"updated": len(ids), "stage": stage}

@app.post("/api/scout")
def run_scout(): return {"added": scout()}

@app.get("/api/config")
def get_cfg(): return cfg()

@app.post("/api/config")
def set_cfg(body: dict):
    json.dump({**cfg(), **body}, open(CFG, "w"), indent=2); return cfg()

@app.post("/api/jobs/{jid}")
def patch(jid: str, body: dict):
    update(jid, **{k: v for k, v in body.items() if k in ("stage", "contact", "draft")}); return job(jid)

@app.post("/api/jobs/{jid}/find-contact")
def find_contact(jid: str):
    key = os.getenv("HUNTER_API_KEY")
    if not key: raise HTTPException(400, "Set HUNTER_API_KEY to look up contacts, or type the email in yourself.")
    r = httpx.get("https://api.hunter.io/v2/domain-search", params={"company": job(jid)["company"], "api_key": key, "limit": 10}).json()
    emails = r.get("data", {}).get("emails", [])
    hr = [e for e in emails if re.search(r"recruit|talent|hr|people|hiring", (e.get("position") or "") + (e.get("department") or ""), re.I)]
    pick = (hr or emails or [{}])[0].get("value", "")
    update(jid, contact=pick); return {"contact": pick, "all": [e["value"] for e in emails]}

@app.post("/api/jobs/{jid}/draft")
def draft(jid: str):
    j = job(jid)
    prompt = (f"Write a short, warm, professional outreach email (under 170 words) to the recruiter for this role.\n"
              f"About the sender:\n{cfg()['profile']}\n\nCompany: {j['company']}\nRole: {j['title']}\n"
              f"Job description:\n{j['description']}\n\nMention one specific detail from the job description. "
              f"Use only sender facts explicitly stated above; do not infer skills, job titles, years, employers, "
              f"or experience from the organization or students mentioned in the profile. Keep bracketed "
              f"placeholders unchanged. First line must be 'Subject: ...', then a blank line, then the body.")
    try:
        response = httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": MODEL, "prompt": prompt, "stream": False},
            timeout=180,
        )
        response.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Could not reach Ollama at {OLLAMA_URL}: {e}") from e
    text = response.json().get("response", "").strip()
    if not text:
        raise HTTPException(502, "Ollama returned an empty draft.")
    update(jid, draft=text); return {"draft": text}

@app.post("/api/jobs/{jid}/gmail")
def to_gmail(jid: str):
    j = job(jid)
    if not j["contact"] or not j["draft"]: raise HTTPException(400, "Add a contact email and a draft first.")
    lines = j["draft"].split("\n")
    subject = lines[0].removeprefix("Subject:").strip() if lines[0].startswith("Subject:") else f"{j['title']} at {j['company']}"
    body = "\n".join(lines[1:] if lines[0].startswith("Subject:") else lines).strip()
    m = MIMEText(body); m["to"], m["subject"] = j["contact"], subject
    gmail().users().drafts().create(userId="me", body={"message": {"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}}).execute()
    update(jid, stage="Emailed"); return {"ok": True}

sched = BackgroundScheduler(); sched.add_job(scout, "interval", hours=6); sched.start()
