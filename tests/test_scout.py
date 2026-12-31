"""Offline tests: every network call goes to a fake transport. Run with: python -m pytest -q"""
import json, os, sys
from pathlib import Path
import httpx, pytest

# Tests always use a throwaway SQLite file, even when .env points the app at a real online database.
os.environ["DATABASE_URL"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sources, contacts, writer
RealClient = httpx.Client

@pytest.fixture(autouse=True)
def no_local_ollama(monkeypatch):
    """Tests must not depend on whether Ollama happens to be running on this machine."""
    monkeypatch.setattr(writer, "ollama_running", lambda: False)

# ---------- matching ----------

def test_role_match_whole_words():
    assert sources.role_match("Senior React Developer", ["react"])
    assert not sources.role_match("Reactive Systems Engineer", ["react"])
    assert sources.role_match("Full Stack Engineer (Node)", ["full stack"])
    assert sources.role_match("Node.js Backend Dev", ["node"])

@pytest.mark.parametrize("loc,ok", [
    ("Bengaluru, India", True), ("Remote (worldwide)", True), ("Remote", True), ("Anywhere", True),
    ("Remote - US only", False), ("Berlin, Germany", False), ("", True), ("Remote, India", True),
])
def test_location_match(loc, ok):
    assert sources.location_match(loc, ["India", "Remote"]) is ok

def test_indian_city_counts_as_india():
    assert sources.location_match("Gurugram", ["India"]) and sources.location_match("Bengaluru, KA", ["India"])
    assert not sources.location_match("Berlin", ["India"])

def test_no_locations_means_everywhere():
    assert sources.location_match("Berlin", [])

# ---------- sources parse real-shaped payloads ----------

def test_sources_parse():
    payloads = {
        "remoteok.com": [{"legal": "notice"}, {"id": "9", "position": "React Dev", "company": "Acme",
                                               "url": "https://remoteok.com/9", "location": "Worldwide", "description": "<p>Hi</p>"}],
        "jobicy.com": {"jobs": [{"id": 5, "jobTitle": "Backend Engineer", "companyName": "Beta",
                                 "url": "https://jobicy.com/5", "jobGeo": "India", "jobDescription": "x"}]},
        "api.ashbyhq.com": {"jobs": [{"id": "a1", "title": "Frontend Engineer", "location": "Bangalore",
                                      "isRemote": True, "jobUrl": "https://jobs.ashbyhq.com/x/a1", "descriptionPlain": "y"}]},
        "smartrecruiters.com": {"content": [{"id": "77", "name": "Web Developer", "company": {"name": "Gamma"},
                                             "location": {"city": "Pune", "country": "in", "remote": False}}]},
    }
    def get(url):
        return next((v for k, v in payloads.items() if k in url), None)
    rok = list(sources.remoteok(get, [], []))
    assert rok[0]["title"] == "React Dev" and rok[0]["description"] == "Hi"
    assert list(sources.jobicy(get, ["node"], []))[0]["location"] == "India"
    ash = list(sources.ashby(get, "x"))[0]
    assert ash["location"] == "Bangalore, Remote"
    sr = list(sources.smartrecruiters(get, "gamma"))[0]
    assert sr["url"] == "https://jobs.smartrecruiters.com/gamma/77" and sr["company"] == "Gamma"

@pytest.mark.parametrize("title,desc,level,want_min,want_text", [
    ("Backend Developer", "You have 3-5 years of experience with Python. Founded 10 years ago.", "", "3", "3–5 yrs"),
    ("Engineer", "Requirements: 2+ years of professional experience in Node; 1+ year AWS.", "", "2", "2+ yrs"),
    ("React Developer", "Experience: 1 - 3 Yrs. Location: Pune", "", "1", "1–3 yrs"),
    ("Engineer", "At least two years working with SQL.", "", "2", "2+ yrs"),
    ("Engineer", "2 ~ 4 years of experience as a frontend engineer", "", "2", "2–4 yrs"),
    ("Engineer", "6 months of experience with React is enough.", "", "0", "Fresher (0–1 yrs)"),
    ("Frontend Developer", "Freshers can apply!", "", "0", "Fresher (0–1 yrs)"),
    ("Software Engineer Intern", "", "", "0", "Fresher (0–1 yrs), guessed from title"),
    ("Senior React Developer", "Great team.", "", "5", "5+ yrs, guessed from title"),
    ("Engineer", "We have been in business for 15 years.", "Entry-level, Mid-level", "0", "Fresher (0–1 yrs), guessed from level"),
    ("Engineer", "Nice office.", "", "", ""),
])
def test_experience_asked_for(title, desc, level, want_min, want_text):
    e = sources.experience(title, desc, level)
    assert (e["exp_min"], e["experience"]) == (want_min, want_text)

def test_dates_salaries_and_recency():
    assert sources.day(1797117159) == sources.day(1797117159000) == "2026-12-12"
    assert sources.day("2026-12-11T04:56:20-05:00") == "2026-12-11"
    assert sources.day("2026-12-09 16:26:12 UTC") == "2026-12-09"
    assert sources.day("garbage") == "" and sources.day(None) == ""
    assert sources.money(170000, 190000, "USD", "yearly") == "$170,000 to $190,000 a year"
    assert sources.money(600000, None, "INR", "per-year-salary") == "₹600,000 a year"
    assert sources.money(0, 0, "USD") == "" and sources.money(None, "x") == ""
    assert sources.recent("", 30) and sources.recent("2001-01-01", 0)
    assert not sources.recent("2001-01-01", 30)

def test_jobicy_keeps_salary_date_and_type():
    get = lambda url: {"jobs": [{"id": 1, "jobTitle": "React Dev", "companyName": "A", "url": "https://jobicy.com/1",
                                 "jobGeo": "India", "pubDate": "2026-12-12T11:58:11+00:00", "salaryMin": 10,
                                 "salaryMax": 20, "salaryCurrency": "USD", "salaryPeriod": "hourly",
                                 "jobType": ["Full-Time"], "jobLevel": "Senior", "jobIndustry": ["Dev"]}]}
    j = list(sources.jobicy(get, ["react"], []))[0]
    assert (j["salary"], j["posted"], j["job_type"], j["level"], j["category"]) == \
           ("$10 to $20 an hour", "2026-12-12", "Full-Time", "Senior", "Dev")

def test_himalayas_ids_have_no_slashes():
    assert sources.himalayas_id("https://himalayas.app/companies/acme/jobs/react-dev") == "him-acme-jobs-react-dev"

def test_adzuna_skipped_without_key(monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    assert list(sources.adzuna(lambda u: 1 / 0, ["react"], ["India"])) == []

# ---------- contacts ----------

SITE = {
    "/robots.txt": "User-agent: *\nDisallow: /private\n",
    "/": '<html><head><title>Acme Labs</title><meta name="description" content="Acme builds billing software for clinics.">'
         '</head><body><a href="/careers">Careers</a><a href="/private/team">Team</a>'
         '<a href="mailto:info@acme.io">Email us</a></body></html>',
    "/careers": '<p>Questions? Write to talent [at] acme [dot] io</p>'
                '<a href="/cdn-cgi/l/email-protection" data-cfemail="CFHEX">[email&#160;protected]</a>',
    "/private/team": "<p>Priya Sharma, Head of Talent: priya.sharma@acme.io</p>",
    "/contact": "<p>hello@acme.io or noreply@acme.io, img logo@2x.png</p>",
}

def cf_encode(email, key=0x42):
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)

def fake_site(calls):
    site = {k: v.replace("CFHEX", cf_encode("hiring@acme.io")) for k, v in SITE.items()}
    def handler(request):
        calls.append(str(request.url))
        if request.url.host == "api.hunter.io":
            return httpx.Response(200, json={"data": {"emails": [
                {"value": "anita@acme.io", "first_name": "Anita", "last_name": "Rao", "position": "Recruiter"}]}})
        if request.url.host not in ("acme.io", "www.acme.io"):
            return httpx.Response(404)
        body = site.get(request.url.path)
        return httpx.Response(200 if body is not None else 404, text=body or "",
                              headers={"content-type": "text/plain" if request.url.path == "/robots.txt" else "text/html"})
    return RealClient(transport=httpx.MockTransport(handler))

def test_domain_from_description_beats_ats_link():
    job = {"company": "Acme Labs", "url": "https://boards.greenhouse.io/acme/jobs/1",
           "description": "Learn more at https://acme.io/about. Apply on LinkedIn https://linkedin.com/x"}
    assert contacts.find_domain(job, lambda u: None, lambda d: False) == "acme.io"

def test_crawl_finds_obfuscated_and_cloudflare_and_respects_robots():
    calls = []
    res = contacts.find_contacts(fake_site(calls), {"company": "Acme", "domain": "acme.io", "description": ""},
                                 mx=lambda d: True, hunter_key="", delay=0)
    emails = [c["email"] for c in res["contacts"]]
    assert {"talent@acme.io", "hiring@acme.io", "info@acme.io", "hello@acme.io"} <= set(emails)
    assert "priya.sharma@acme.io" not in emails, "robots.txt disallows /private"
    assert not any("noreply" in e or "png" in e for e in emails)
    assert emails[0] in ("talent@acme.io", "hiring@acme.io"), "HR mailboxes rank first"
    assert res["about"].startswith("Acme builds billing software")
    assert not any("api.hunter.io" in c for c in calls), "no Hunter call when free search found HR"
    assert not any(c["kind"] == "guess" for c in res["contacts"])

def test_job_post_email_ranks_first():
    res = contacts.find_contacts(fake_site([]), {"company": "Acme", "domain": "acme.io",
                                 "description": "Send your CV to ravi.k@gmail.com"}, mx=lambda d: True, hunter_key="", delay=0)
    assert res["contacts"][0]["email"] == "ravi.k@gmail.com"

def test_guesses_then_hunter_when_site_has_nothing():
    calls = []
    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "api.hunter.io":
            return httpx.Response(200, json={"data": {"emails": [
                {"value": "anita@empty.in", "first_name": "Anita", "last_name": "Rao", "position": "Talent Acquisition"}]}})
        return httpx.Response(200, text="<html>nothing here</html>", headers={"content-type": "text/html"})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = contacts.find_contacts(client, {"company": "Empty", "domain": "empty.in", "description": ""},
                                 mx=lambda d: True, hunter_key="KEY", delay=0)
    assert res["hunter_used"] and calls.count("api.hunter.io") == 1
    top = res["contacts"][0]
    assert top["email"] == "anita@empty.in" and top["name"] == "Anita Rao"
    assert {"careers@empty.in", "hr@empty.in"} <= {c["email"] for c in res["contacts"]}

def test_follows_moved_domain_sitemap_and_script_emails():
    """micro1.io -> micro1.ai; the contact page is only in the sitemap; one address only appears in page data."""
    pages = {
        ("micro1.io", "/"): (301, {"location": "https://www.micro1.ai/"}, ""),
        ("www.micro1.ai", "/"): (200, {}, '<html><title>micro1</title><script>{"email":"talent@micro1.ai"}</script></html>'),
        ("www.micro1.ai", "/sitemap.xml"): (200, {"content-type": "application/xml"},
            "<urlset><loc>https://www.micro1.ai/company/reach-us-2024</loc><loc>https://www.micro1.ai/blog/x</loc></urlset>"),
        ("www.micro1.ai", "/company/reach-us-2024"): (200, {}, "<p>Write to hello@micro1.ai</p>"),
    }
    def handler(request):
        code, headers, body = pages.get((request.url.host, request.url.path), (404, {}, ""))
        return httpx.Response(code, headers={"content-type": "text/html", **headers}, text=body)
    res = contacts.find_contacts(RealClient(transport=httpx.MockTransport(handler)),
                                 {"company": "micro1", "domain": "micro1.io", "description": ""},
                                 mx=lambda d: True, hunter_key="", delay=0)
    emails = [c["email"] for c in res["contacts"]]
    assert res["domain"] == "micro1.ai"
    assert emails[0] == "talent@micro1.ai" and "hello@micro1.ai" in emails

def test_published_address_on_sister_domain_beats_guesses():
    pages = {"/": '<html><a href="/contact">Contact</a></html>', "/contact": "<p>Mail Info@overturerede.com</p>"}
    def handler(request):
        body = pages.get(request.url.path)
        return httpx.Response(200 if body else 404, text=body or "", headers={"content-type": "text/html"})
    res = contacts.find_contacts(RealClient(transport=httpx.MockTransport(handler)),
                                 {"company": "Overture Rede", "domain": "overturerede.in", "description": ""},
                                 mx=lambda d: True, hunter_key="", delay=0)
    assert res["contacts"][0]["email"] == "info@overturerede.com"
    assert all(c["score"] < res["contacts"][0]["score"] for c in res["contacts"] if c["kind"] == "guess")

def test_domain_guess_needs_the_company_name():
    page = lambda u: (u, "<html><title>SYD | Sydney property</title></html>")
    assert contacts.find_domain({"company": "Syd Life AI"}, page, lambda d: d == "syd.com") == ""

def test_cached_company_is_not_crawled_again():
    calls = []
    cached = {"domain": "acme.io", "about": "x", "hunter_used": True,
              "contacts": [{"email": "talent@acme.io", "where": "https://acme.io/careers", "context": ""}]}
    res = contacts.find_contacts(fake_site(calls), {"company": "Acme", "description": ""}, cached=cached,
                                 mx=lambda d: True, hunter_key="KEY")
    assert calls == [] and res["contacts"][0]["email"] == "talent@acme.io"

# ---------- writer ----------

def fake_gemini(replies, seen):
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": replies.pop(0)}]}}]})
    return httpx.Client(transport=httpx.MockTransport(handler))

def test_writer_rewrites_ai_sounding_draft(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k"); monkeypatch.setenv("AI_PROVIDER", "auto")
    bad = "Subject: Exciting opportunity!\n\nI hope this email finds you well. We leverage synergy — truly."
    good = "**Subject:** three engineers for your react role\n\nHi Priya,\n\nSaw you're hiring a React dev for the billing dashboard. Can I send three profiles?\n\nThanks,\nMubin"
    seen = []
    out = writer.write({"title": "React Developer", "company": "Acme", "description": "billing dashboard"},
                       "placement", "I'm Mubin at NavGurukul.", "profiles", about="Acme builds billing software",
                       contact_name="Priya Sharma", client=fake_gemini([bad, good], seen))
    assert out.startswith("Subject: three engineers for your react role\n\nHi Priya")
    assert len(seen) == 2 and "Rewrite it to fix" in seen[1]["contents"][0]["parts"][0]["text"]
    assert "Address them by first name: Priya." in seen[0]["contents"][0]["parts"][0]["text"]

def test_collaboration_prompt_and_style_sample():
    p = writer.build_prompt({"title": "SDE", "company": "Acme"}, "collaboration", "facts", "pitch",
                            style_sample="Hey, quick one...", note="we met at JSConf")
    assert "propose a collaboration" in p and "Hey, quick one" in p and "JSConf" in p and "Hi there," in p

def test_provider_selection(monkeypatch):
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "AI_PROVIDER"): monkeypatch.delenv(k, raising=False)
    assert writer.provider() == "ollama"
    monkeypatch.setenv("OPENAI_API_KEY", "x"); assert writer.provider() == "openai"
    monkeypatch.setenv("GEMINI_API_KEY", "x"); assert writer.provider() == "gemini"
    monkeypatch.setattr(writer, "ollama_running", lambda: True)
    assert writer.provider() == "ollama"   # open source first when it's running

# ---------- app ----------

@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_EVERY_HOURS", "0")
    import app
    monkeypatch.setattr(app, "DB", str(tmp_path / "t.db")); monkeypatch.setattr(app, "CFG", tmp_path / "c.json")
    monkeypatch.setattr(app, "HERE", tmp_path)
    # Tests use their own boards; the suggested companies would reach the real job sites.
    monkeypatch.setitem(app.DEFAULT_CFG, "boards", [])
    app.migrate()
    from fastapi.testclient import TestClient
    with app.db() as c:
        for i in (1, 2):
            c.execute("insert into jobs(id,title,company,url,source,description,domain) values(?,?,?,?,?,?,?)",
                      (f"j{i}", f"React Dev {i}", "Acme", "https://x", "Test", "", "acme.io"))
    return app, TestClient(app.app)

def test_board_jobs_skip_age_limit(api):
    app, _ = api
    c = {**app.cfg(), "roles": ["react"], "locations": ["India"], "max_age_days": 30}
    old = {"title": "React Developer", "location": "Pune", "posted": "2020-01-01", "exp_min": ""}
    assert app.wanted({**old, "source": "Greenhouse"}, c)      # still listed, so still open
    assert not app.wanted({**old, "source": "RemoteOK"}, c)    # job sites keep stale posts

def test_suggested_boards_added_once(api):
    app, client = api
    app.set_setting("config", json.dumps({"boards": ["lever:acme"]}))
    app.add_suggested_boards()
    boards = app.cfg()["boards"]
    assert boards[0] == "lever:acme" and len(boards) == 1 + len(app.sources.SUGGESTED_BOARDS) >= 21
    client.post("/api/config", json={"boards": ["lever:acme"]})   # the user deletes them
    app.add_suggested_boards()
    assert app.cfg()["boards"] == ["lever:acme"]
    assert client.get("/api/boards/suggested").json()["boards"] == app.sources.SUGGESTED_BOARDS

def test_config_validation(api):
    app, client = api
    assert client.post("/api/config", json={"boards": ["greenhouse:razorpay", "ashby:notion"]}).status_code == 200
    r = client.post("/api/config", json={"boards": ["razorpay"]})
    assert r.status_code == 422 and "greenhouse:razorpay" in r.json()["detail"]
    assert client.post("/api/config", json={"nope": 1}).status_code == 422
    assert client.post("/api/config", json={"roles": "react"}).status_code == 422

def test_second_job_at_same_company_uses_cache(api, monkeypatch):
    app, client = api
    calls = []
    monkeypatch.setattr(app.httpx, "Client", lambda **kw: fake_site(calls))
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    monkeypatch.setenv("HUNTER_API_KEY", "")
    r1 = client.post("/api/jobs/j1/find-contact").json()
    n = len(calls)
    r2 = client.post("/api/jobs/j2/find-contact").json()
    assert n > 0 and len(calls) == n, "second lookup must not touch the network"
    assert r1["contact"] == r2["contact"] and r1["contact"] in ("talent@acme.io", "hiring@acme.io")
    jobs = {j["id"]: j for j in client.get("/api/jobs").json()}
    assert jobs["j2"]["contacts"] and jobs["j2"]["domain"] == "acme.io"

def test_gmail_message_with_attachment(api, tmp_path):
    app, _ = api
    (tmp_path / "brochure.pdf").write_bytes(b"%PDF-1.4 test")
    m = app.build_message("a@b.com", "hi", "body", ["brochure.pdf"])
    assert m.is_multipart() and m.get_payload()[1].get_filename() == "brochure.pdf"
    assert app.split_draft("Subject: hello there\n\nHi,\nx", "fb") == ("hello there", "Hi,\nx")

def test_scout_filters_and_dedupes(api, monkeypatch):
    app, client = api
    def fake_source(get, roles, locations):
        yield sources._job("a-1", "React Developer", "Zeta", "u", "A", "", "Pune, India")
        yield sources._job("a-2", "Sales Manager", "Zeta", "u", "A", "", "India")
        yield sources._job("a-3", "Backend Engineer", "Zeta", "u", "A", "", "Remote - US only")
    def same_job_elsewhere(get, roles, locations):
        yield sources._job("b-1", "React Developer", "zeta", "u", "B", "", "Remote")
    monkeypatch.setattr(sources, "AGGREGATORS", {"a": fake_source, "b": same_job_elsewhere})
    client.post("/api/config", json={"roles": ["react", "backend"], "locations": ["India", "Remote"]})
    r = client.post("/api/scout").json()
    assert r["added"] == 1
    titles = [j["title"] for j in client.get("/api/jobs").json()]
    assert titles.count("React Developer") == 1 and "Sales Manager" not in titles and "Backend Engineer" not in titles

def test_experience_filter_setting_and_old_jobs(api, monkeypatch, tmp_path):
    app, client = api
    def fake_source(get, roles, locations):
        yield sources._job("x-1", "React Developer", "A", "u", "X", "Freshers welcome", "India")
        yield sources._job("x-2", "React Developer", "B", "u", "X", "Needs 4+ years of experience", "India")
        yield sources._job("x-3", "React Developer", "C", "u", "X", "Nothing about it", "India")
    monkeypatch.setattr(sources, "AGGREGATORS", {"x": fake_source})
    assert client.post("/api/config", json={"max_experience": "two"}).status_code == 422
    client.post("/api/config", json={"roles": ["react"], "locations": ["India"], "max_experience": 2})
    client.post("/api/scout")
    got = {j["company"]: j for j in client.get("/api/jobs").json() if j["source"] == "X"}
    assert set(got) == {"A", "C"}, "4+ years is skipped; a post that doesn't say is kept"
    assert got["A"]["exp_min"] == "0" and got["C"]["experience"] == ""
    # Jobs saved before this feature get their experience read once on upgrade.
    import sqlite3
    old = tmp_path / "old.db"
    with sqlite3.connect(old) as c:
        c.execute("create table jobs(id text primary key, title text, company text, url text, source text, "
                  "description text, stage text default 'Found', contact text default '', draft text default '', "
                  "created timestamp default current_timestamp)")
        c.execute("insert into jobs(id,title,description) values('o1','Dev','2-3 years of experience')")
    monkeypatch.setattr(app, "DB", str(old)); app.migrate()
    assert dict(app.job("o1"))["experience"] == "2–3 yrs"

def test_keys_saved_from_the_page_masked_and_removable(api, monkeypatch):
    app, client = api
    monkeypatch.delenv("HUNTER_API_KEY", raising=False); monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    r = client.post("/api/keys", json={"HUNTER_API_KEY": "hk_secret_123456789", "ADZUNA_APP_ID": "abc"})
    keys = {k["name"]: k for k in r.json()}
    assert keys["HUNTER_API_KEY"]["set"] and keys["HUNTER_API_KEY"]["value"] == "…6789"
    assert "hk_secret" not in client.get("/api/keys").text, "a secret is never sent back in full"
    assert keys["ADZUNA_APP_ID"]["value"] == "abc"          # not secret, shown as is
    assert 'HUNTER_API_KEY=\'hk_secret_123456789\'' in (app.HERE / ".env").read_text()
    import os; assert os.environ["HUNTER_API_KEY"] == "hk_secret_123456789"   # works without restart
    client.post("/api/keys", json={"HUNTER_API_KEY": ""})
    assert "HUNTER_API_KEY" not in (app.HERE / ".env").read_text() and "HUNTER_API_KEY" not in os.environ
    assert client.post("/api/keys", json={"PATH": "x"}).status_code == 422
    assert client.post("/api/keys", json={"HUNTER_API_KEY": "a\nB=1"}).status_code == 422
    assert client.post("/api/keys", content='{"HUNTER_API_KEY":"x"}',
                       headers={"content-type": "text/plain"}).status_code in (415, 422)
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)

# ---------- online: login, schedule, Postgres, Gmail sign-in ----------

def test_password_login(api, monkeypatch):
    app, client = api
    monkeypatch.setenv("APP_PASSWORD", "correct horse")
    assert client.get("/api/jobs").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/healthz").json() == {"ok": True}, "health check stays open for Render"
    async def no_wait(seconds): return None
    monkeypatch.setattr(app.asyncio, "sleep", no_wait)
    assert client.post("/login", data={"password": "wrong"}).status_code == 401
    r = client.post("/login", data={"password": "correct horse"}, follow_redirects=False)
    assert r.status_code == 303 and app.SESSION_COOKIE in r.cookies
    assert client.get("/api/jobs").status_code == 200
    monkeypatch.setenv("APP_PASSWORD", "changed")   # a new password signs everyone out
    assert client.get("/api/jobs").status_code == 401

def test_render_refuses_to_run_without_a_password(api, monkeypatch):
    app, client = api
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.setattr(app, "ON_RENDER", True)
    r = client.get("/api/jobs")
    assert r.status_code == 503 and "APP_PASSWORD" in r.text

def test_cron_needs_the_secret(api, monkeypatch):
    app, client = api
    monkeypatch.setenv("APP_PASSWORD", "pw")
    monkeypatch.setattr(app, "scout", lambda: {"added": 3, "by_source": {}})
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert client.post("/api/cron/scout", headers={"Authorization": "Bearer "}).status_code == 401
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    assert client.post("/api/cron/scout", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/api/cron/scout", headers={"Authorization": "Bearer s3cret"}).json()["added"] == 3

def test_postgres_sql_is_translated(monkeypatch):
    import app
    seen = []
    class FakePg:
        def execute(self, sql, params): seen.append((sql, params)); return self
    conn = app.db.__new__(app.db); conn.c = FakePg()
    monkeypatch.setattr(app, "DATABASE_URL", "postgresql://example")
    conn.execute("select id from jobs where id like 'him-http%' and title=?", ["x"])
    assert seen == [("select id from jobs where id like 'him-http%%' and title=%s", ("x",))]

def test_settings_and_keys_are_kept_in_the_database_online(api, monkeypatch):
    app, client = api
    client.post("/api/config", json={"roles": ["react"]})
    assert json.loads(app.setting("config"))["roles"] == ["react"]
    monkeypatch.setattr(app, "HOSTED", True)
    monkeypatch.delenv("HUNTER_API_KEY", raising=False)
    client.post("/api/keys", json={"HUNTER_API_KEY": "hk_online_123456"})
    assert app.setting("key:HUNTER_API_KEY") == "hk_online_123456"
    assert not (app.HERE / ".env").exists(), "online, nothing is written to the server's files"
    monkeypatch.delenv("HUNTER_API_KEY")
    app.load_saved_keys()                       # after a restart
    import os; assert os.environ["HUNTER_API_KEY"] == "hk_online_123456"
    client.post("/api/keys", json={"HUNTER_API_KEY": ""})
    assert app.setting("key:HUNTER_API_KEY") is None and "HUNTER_API_KEY" not in os.environ

def test_gmail_web_sign_in(api, monkeypatch):
    app, client = api
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("PUBLIC_URL", "https://scout.example.com")
    assert client.get("/api/status").json()["gmail_web"] is True
    r = client.get("/auth/gmail", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://accounts.google.com/")
    assert "redirect_uri=https%3A%2F%2Fscout.example.com%2Fauth%2Fgmail%2Fcallback" in r.headers["location"]
    state = json.loads(app.setting("gmail_oauth"))["state"]
    bad = client.get(f"/auth/gmail/callback?state=forged&code=x", follow_redirects=False)
    assert bad.headers["location"] == "/?gmail=failed" and app.setting("gmail_oauth") is None
    client.get("/auth/gmail", follow_redirects=False)
    state = json.loads(app.setting("gmail_oauth"))["state"]
    from google_auth_oauthlib.flow import Flow
    def fake_fetch(self, code): self.oauth2session.token = {"access_token": "at", "refresh_token": "rt", "token_type": "Bearer",
                                                                 "expires_at": __import__("time").time() + 3600}
    monkeypatch.setattr(Flow, "fetch_token", fake_fetch)
    ok = client.get(f"/auth/gmail/callback?state={state}&code=abc", follow_redirects=False)
    assert ok.headers["location"] == "/?gmail=connected"
    assert json.loads(app.load_token())["refresh_token"] == "rt"
    assert client.get("/api/status").json()["gmail"] is True

# ---------- India and the Slack digest ----------

@pytest.mark.parametrize("loc,desc,want", [
    ("Bengaluru, Karnataka", "", "India"), ("India, United States", "", "India"), ("Gurugram", "", "India"),
    ("Remote (worldwide)", "", "Remote, open to India"), ("APAC", "", "Remote, open to India"),
    ("Remote", "We're hiring engineers based in India.", "Remote, open to India"),
    ("Remote", "Work in IST hours.", "Remote, open to India"),
    ("Remote", "", "Remote, region not said"), ("", "", "Remote, region not said"),
    ("Remote - US only", "", "Outside India"), ("Berlin, Germany", "", "Outside India"),
    ("Remote, Germany", "", "Outside India"), ("Indiana, US", "", "Outside India"),
])
def test_region(loc, desc, want):
    assert sources.region(loc, desc) == want

def test_digest_picks_india_freshers_and_formats():
    import digest
    jobs = [
        {"id": "1", "title": "React Dev", "company": "A", "region": "India", "exp_min": "0", "posted": "2026-12-01"},
        {"id": "2", "title": "Node Dev", "company": "B", "region": "Remote, open to India", "exp_min": "", "posted": "2026-12-10"},
        {"id": "3", "title": "Senior Dev", "company": "C", "region": "India", "exp_min": "5", "posted": "2026-12-10"},
        {"id": "4", "title": "React Dev", "company": "D", "region": "Outside India", "exp_min": "0", "posted": "2026-12-10"},
        {"id": "5", "title": "Python Dev", "company": "E", "region": "India", "exp_min": "", "posted": "2026-12-15"},
    ]
    assert [j["id"] for j in digest.pick(jobs, 1)] == ["1", "5", "2"]
    j = {**jobs[0], "url": "https://jobs.example/1", "location": "Pune, India", "domain": "a.com",
         "experience": "Fresher (0–1 yrs)", "description": "Build React <apps> with TypeScript. We ship daily. More text.",
         "contacts": [{"email": "careers@a.com", "kind": "guess"}]}
    text = digest.job_text(j)
    assert "<https://jobs.example/1|React Dev>" in text and "careers@a.com (guess, not confirmed)" in text
    assert "&lt;apps&gt;" in text and "React, TypeScript" in text and "<https://a.com|a.com>" in text
    msg = digest.message([j], added=4, total_new=3)
    assert msg["blocks"][0]["text"]["text"] == "1 new India / fresher job" and len(msg["blocks"]) == 4
    assert "no new India" in digest.message([], 0, 0)["text"]

def test_cron_sends_slack_digest_once(api, monkeypatch):
    app, client = api
    import digest
    monkeypatch.setenv("APP_PASSWORD", "pw"); monkeypatch.setenv("CRON_SECRET", "s")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    def fake_source(get, roles, locations):
        yield sources._job("f-1", "React Developer", "Zeta", "https://z/1", "F", "Freshers welcome.", "Pune, India")
        yield sources._job("f-2", "React Developer II", "Omega", "https://o/1", "F", "5+ years of experience", "India")
        yield sources._job("f-3", "React Engineer", "Kappa", "https://k/1", "F", "", "Remote - US only")
    monkeypatch.setattr(sources, "AGGREGATORS", {"f": fake_source})
    with app.db() as c: c.execute("update jobs set stage='Closed'")
    looked = []
    monkeypatch.setattr(app, "lookup_contacts", lambda jid: looked.append(jid) or
                        {"domain": "zeta.in", "contacts": [{"email": "hr@zeta.in", "kind": "hr mailbox"}]})
    posts = []
    monkeypatch.setattr(digest, "post", lambda hook, payload, client=None: posts.append(payload))
    client.post("/api/config", json={"roles": ["react"], "locations": ["India", "Remote"]})
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert r["added"] == 2 and {k: r["digest"][k] for k in ("sent", "waiting", "slack")} == {"sent": 1, "waiting": 0, "slack": "sent"}
    assert looked == ["f-1"] and "hr@zeta.in" in json.dumps(posts[0])
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert r["digest"]["sent"] == 0 and "no new India" in posts[1]["text"]

def test_cron_still_works_when_slack_fails(api, monkeypatch):
    app, client = api
    import digest
    monkeypatch.setenv("CRON_SECRET", "s"); monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    monkeypatch.setattr(app, "scout", lambda: {"added": 0, "by_source": {}})
    def boom(*a, **k): raise RuntimeError("Slack said 404: no_service")
    monkeypatch.setattr(digest, "post", boom)
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert r["digest"]["sent"] == 0 and "no_service" in r["digest"]["slack"]

@pytest.mark.parametrize("loc,city", [
    ("Bangalore, Karnataka, India", "Bengaluru"), ("Gurgaon", "Gurugram"), ("Pune / Bengaluru", "Pune, Bengaluru"),
    ("Delhi NCR, New Delhi", "Delhi"), ("Hinjewadi, Pune", "Pune"), ("Remote (worldwide)", ""),
    ("India", ""), ("Salem, Oregon", ""), ("Indiana, US", ""),
])
def test_india_city(loc, city):
    assert sources.india_city(loc) == city

def test_digest_city_list():
    import digest
    pune = {"region": "India", "city": "Pune", "exp_min": "0"}
    blr = {"region": "India", "city": "Bengaluru", "exp_min": "0"}
    remote = {"region": "Remote, open to India", "city": "", "exp_min": "0"}
    india = {"region": "India", "city": "", "exp_min": "0"}
    assert [digest.fits(j, 1, ["bangalore"]) for j in (pune, blr, remote, india)] == [False, True, True, False]
    assert all(digest.fits(j, 1, []) for j in (pune, blr, remote, india))
    assert "*Pune*" in digest.job_text({**pune, "title": "Dev", "company": "A", "location": "Pune, MH"})

# ---------- company directory ----------

def test_company_directory_builds_and_is_reused(api, monkeypatch):
    app, client = api
    monkeypatch.setattr(app.httpx, "Client", lambda **kw: fake_site([]))
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    monkeypatch.setenv("HUNTER_API_KEY", "")
    client.post("/api/jobs/j1/find-contact")
    book = client.get("/api/companies").json()
    acme = next(c for c in book["companies"] if c["domain"] == "acme.io")
    assert acme["name"] == "Acme" and acme["status"] == "New" and acme["people"] >= 1 and acme["jobs"] >= 1

    # Someone you know at the company is offered for the next job there.
    r = client.post("/api/companies/acme.io/people", json={"email": "Priya.Shah@acme.io", "name": "Priya Shah", "title": "Talent lead"})
    assert any(p["email"] == "priya.shah@acme.io" for p in r.json()["people"])
    assert client.post("/api/companies/acme.io/people", json={"email": "nope"}).status_code == 422
    found = client.post("/api/jobs/j2/find-contact").json()
    assert "priya.shah@acme.io" in [c["email"] for c in found["contacts"]]

    # Emailing moves the company forward and is remembered.
    client.post("/api/jobs/j2", json={"contact": "priya.shah@acme.io", "stage": "Emailed"})
    d = client.get("/api/companies/acme.io").json()
    assert d["status"] == "Contacted" and d["outreach"][0]["email"] == "priya.shah@acme.io"
    assert next(p for p in d["people"] if p["email"] == "priya.shah@acme.io")["status"] == "Emailed"
    client.post("/api/jobs/j2", json={"stage": "Emailed"})   # same job again: not logged twice
    assert len(client.get("/api/companies/acme.io").json()["outreach"]) == 1
    client.post("/api/jobs/bulk-stage", json={"ids": ["j2"], "stage": "Replied"})
    assert client.get("/api/companies/acme.io").json()["status"] == "In conversation"
    assert client.get("/api/jobs/j1").json()["company_book"]["emails_sent"] == 1

    # Your own status is never overwritten by job stages.
    client.post("/api/companies/acme.io", json={"status": "Partner", "notes": "Hired 2 in 2026"})
    client.post("/api/jobs/j1", json={"contact": "hr@acme.io", "stage": "Interview"})
    assert client.get("/api/companies/acme.io").json()["status"] == "Partner"
    assert client.post("/api/companies/acme.io", json={"status": "Best"}).status_code == 422

    csv_text = client.get("/api/companies/export.csv").text
    assert "priya.shah@acme.io" in csv_text and "Hired 2 in 2026" in csv_text

def test_directory_backfilled_from_existing_data(api):
    app, client = api
    with app.db() as c:
        c.execute("drop table people"); c.execute("drop table outreach")
        c.execute("insert into companies(domain,data) values(?,?)",
                  ("acme.io", json.dumps({"about": "Payments", "contacts": [{"email": "hr@acme.io", "kind": "hr mailbox", "score": 90, "where": "x"}]})))
        c.execute("update jobs set stage='Emailed', contact='hr@acme.io' where id='j1'")
    app.migrate()
    d = client.get("/api/companies/acme.io").json()
    assert d["name"] == "Acme" and d["about"] == "Payments" and d["status"] == "Contacted"
    assert [p["email"] for p in d["people"]] == ["hr@acme.io"] and len(d["outreach"]) == 1

def test_slack_mentions_earlier_contact():
    import digest
    j = {"title": "Dev", "company": "A", "region": "India", "company_book": {"emails_sent": 2, "status": "Contacted",
         "last": {"sent": "2026-12-01 10:00", "email": "hr@a.com", "job_title": "Intern"}}}
    assert "Contacted before: 2 email(s), last 2026-12-01 to hr@a.com about Intern" in digest.job_text(j)


# ---------- email digest ----------

def _india_jobs(monkeypatch, app):
    def fake_source(get, roles, locations):
        yield sources._job("m-1", "React Developer", "Zeta", "https://z/1", "F", "Freshers welcome. Build React apps.", "Pune, India")
    monkeypatch.setattr(sources, "AGGREGATORS", {"f": fake_source})
    with app.db() as c: c.execute("update jobs set stage='Closed'")
    monkeypatch.setattr(app, "lookup_contacts", lambda jid: {"domain": "zeta.in", "contacts": [{"email": "hr@zeta.in", "kind": "hr mailbox"}]})

def test_email_digest_through_gmail(api, monkeypatch):
    app, client = api
    import base64, email, email.header
    monkeypatch.setenv("CRON_SECRET", "s"); monkeypatch.setenv("DIGEST_EMAIL_TO", "me@example.org")
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    _india_jobs(monkeypatch, app)
    sent = []
    class FakeGmail:
        def users(self): return self
        def messages(self): return self
        def send(self, userId, body): sent.append(body["raw"]); return self
        def execute(self): return {}
    monkeypatch.setattr(app, "load_token", lambda: "{}")
    monkeypatch.setattr(app, "gmail", lambda: FakeGmail())
    client.post("/api/config", json={"roles": ["react"], "locations": ["India"]})
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert {k: r["digest"][k] for k in ("sent", "waiting", "email")} == {"sent": 1, "waiting": 0, "email": "sent"}
    msg = email.message_from_bytes(base64.urlsafe_b64decode(sent[0]))
    subj = str(email.header.make_header(email.header.decode_header(msg["subject"])))
    assert msg["to"] == "me@example.org" and subj.startswith("1 new India / fresher job")
    html = [p for p in msg.walk() if p.get_content_type() == "text/html"][0].get_payload(decode=True).decode()
    assert "React Developer" in html and "hr@zeta.in" in html and "Pune" in html and "https://z/1" in html
    # Nothing new: no second email.
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert r["digest"]["sent"] == 0 and len(sent) == 1

def test_email_digest_through_resend_and_failure_keeps_jobs(api, monkeypatch):
    app, client = api
    monkeypatch.setenv("APP_PASSWORD", ""); monkeypatch.setenv("DIGEST_EMAIL_TO", "me@example.org")
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(app, "load_token", lambda: None)
    monkeypatch.delenv("RESEND_API_KEY", raising=False); monkeypatch.delenv("SMTP_HOST", raising=False)
    _india_jobs(monkeypatch, app)
    client.post("/api/config", json={"roles": ["react"], "locations": ["India"]})
    client.post("/api/scout")
    r = client.post("/api/digest/send")
    assert r.status_code == 400 and "Connect Gmail" in r.json()["detail"]
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    calls = []
    def fake_post(url, **kw):
        calls.append((url, kw))
        return httpx.Response(500 if len(calls) == 1 else 200, text="boom")
    monkeypatch.setattr(app.httpx, "post", fake_post)
    r = client.post("/api/digest/send")
    assert r.status_code == 502 and "Resend said 500" in r.json()["detail"]
    r = client.post("/api/digest/send").json()     # the job wasn't marked sent, so it goes again
    assert r["sent"] == 1 and calls[1][1]["json"]["to"] == ["me@example.org"]
    assert "Bearer re_test" == calls[1][1]["headers"]["Authorization"]

def test_slack_token_posts_and_check(api, monkeypatch):
    app, client = api
    import digest
    monkeypatch.setenv("APP_PASSWORD", "")
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False); monkeypatch.delenv("DIGEST_EMAIL_TO", raising=False)
    monkeypatch.delenv("SLACK_TOKEN", raising=False)
    assert client.post("/api/slack/check").status_code == 400
    monkeypatch.setenv("SLACK_TOKEN", "xoxb-1"); monkeypatch.setenv("SLACK_CHANNEL", "#jobs")
    seen = []
    def handler(req):
        seen.append((str(req.url), req.headers["authorization"], json.loads(req.content or b"{}")))
        if req.url.path.endswith("auth.test"):
            return httpx.Response(200, json={"ok": True, "team": "NavGurukul", "user": "scout", "bot_id": "B1"})
        return httpx.Response(200, json={"ok": False, "error": "not_in_channel"} if len(seen) == 2 else {"ok": True})
    monkeypatch.setattr(digest.httpx, "Client", lambda **kw: RealClient(transport=httpx.MockTransport(handler)))
    r = client.post("/api/slack/check").json()
    assert r["ok"] and r["team"] == "NavGurukul" and r["bot"] and not r["expires"]
    _india_jobs(monkeypatch, app)
    client.post("/api/config", json={"roles": ["react"], "locations": ["India"]})
    client.post("/api/scout")
    r = client.post("/api/digest/send")
    assert r.status_code == 502 and "invite the app" in r.json()["detail"]
    r = client.post("/api/digest/send").json()
    assert r["sent"] == 1 and r["slack"] == "sent"
    url, auth, body = seen[-1]
    assert url.endswith("chat.postMessage") and auth == "Bearer xoxb-1" and body["channel"] == "#jobs" and body["blocks"]
    monkeypatch.setenv("SLACK_TOKEN", "xoxe.xoxp-1")
    assert client.post("/api/slack/check").json()["expires"]

def test_digest_email_is_a_setting(api, monkeypatch):
    app, client = api
    monkeypatch.delenv("DIGEST_EMAIL_TO", raising=False); monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SLACK_TOKEN", raising=False)
    assert app.digest_targets() == []
    r = client.post("/api/config", json={"digest_email": "me@example.org,  you@example.org "})
    assert r.status_code == 200 and r.json()["digest_email"] == "me@example.org, you@example.org"
    assert app.digest_targets() == ["email"] and app.digest_email() == "me@example.org, you@example.org"
    r = client.post("/api/config", json={"digest_email": "me@example"})
    assert r.status_code == 422 and "me@example" in r.json()["detail"]
    client.post("/api/config", json={"digest_email": ""})
    monkeypatch.setenv("DIGEST_EMAIL_TO", "old@example.org")   # set in Render earlier: still used
    assert app.digest_email() == "old@example.org"

def test_gmail_api_switched_off_is_explained(api, monkeypatch):
    app, client = api
    class Resp: status = 403
    class FakeHttpError(Exception):
        resp = Resp()
    err = FakeHttpError('<HttpError 403 "Gmail API has not been used in project 123456 before or it is disabled. '
                        'Enable it by visiting ...". Details: "[{\'reason\': \'accessNotConfigured\'}]">')
    msg = app.gmail_problem(err)
    assert "switched off" in msg and "gmail.googleapis.com?project=123456" in msg
    class Bad:
        def users(self): return self
        def messages(self): return self
        def drafts(self): return self
        def send(self, **kw): return self
        def create(self, **kw): return self
        def execute(self): raise err
    monkeypatch.setattr(app, "load_token", lambda: "{}")
    monkeypatch.setattr(app, "gmail", lambda: Bad())
    with pytest.raises(RuntimeError, match="switched off"):
        app.send_email("me@example.org", "s", "<p>h</p>", "t")
    client.post("/api/jobs/j1", json={"contact": "hr@acme.io", "draft": "Subject: hi\n\nHello"})
    r = client.post("/api/jobs/j1/gmail")
    assert r.status_code == 502 and "switched off" in r.json()["detail"]

# ---------- automatic drafts ----------

def test_partnership_prompt_says_where_we_saw_the_role():
    p = writer.build_prompt({"title": "React Intern", "company": "Zeta", "source": "Himalayas", "url": "https://h/1",
                             "domain": "zeta.in", "description": "Build UI"}, "partnership", "We are NavGurukul.", "Hire our students")
    assert "Where we saw the role: Himalayas (https://h/1)" in p and "Their website: zeta.in" in p
    assert "considering a few of our students" in p
    assert "Where we saw" not in writer.build_prompt({"title": "x", "source": "Himalayas"}, "placement", "p", "q")

def test_digest_writes_drafts_for_confirmed_emails_only(api, monkeypatch):
    app, client = api
    import base64, email, email.header
    monkeypatch.setenv("CRON_SECRET", "s"); monkeypatch.setenv("DIGEST_EMAIL_TO", "me@example.org")
    monkeypatch.setenv("GEMINI_API_KEY", "g"); monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    def fake_source(get, roles, locations):
        yield sources._job("d-1", "React Developer", "Zeta", "https://z/1", "Himalayas", "Freshers welcome.", "Pune, India")
        yield sources._job("d-2", "React Intern", "Zeta", "https://z/2", "Himalayas", "Freshers welcome.", "Pune, India")
        yield sources._job("d-3", "React Trainee", "Guessco", "https://g/1", "Himalayas", "Freshers welcome.", "Delhi, India")
    monkeypatch.setattr(sources, "AGGREGATORS", {"f": fake_source})
    with app.db() as c: c.execute("update jobs set stage='Closed'")
    found = {"Zeta": ("zeta.in", [{"email": "careers@zeta.in", "kind": "hr mailbox", "score": 90, "name": ""}]),
             "Guessco": ("guessco.com", [{"email": "hr@guessco.com", "kind": "guess", "score": 30}])}
    def fake_lookup(jid):
        j = app.job(jid); dom, people = found[j["company"]]
        app.update(jid, domain=dom, contacts=json.dumps(people))
        return {"domain": dom, "contacts": people}
    monkeypatch.setattr(app, "lookup_contacts", fake_lookup)
    wrote = []
    monkeypatch.setattr(app.writer, "write", lambda j, mode, *a, **k: wrote.append((j["id"], mode, j.get("source"))) or
                        "Subject: students for your react role\n\nHi Zeta team,\nWe are NavGurukul.")
    drafts, sent = [], []
    class FakeGmail:
        def users(self): return self
        def drafts(self): self.kind = "draft"; return self
        def messages(self): self.kind = "send"; return self
        def create(self, userId, body): drafts.append(body["message"]["raw"]); return self
        def send(self, userId, body): sent.append(body["raw"]); return self
        def execute(self): return {}
    monkeypatch.setattr(app, "load_token", lambda: "{}")
    monkeypatch.setattr(app, "gmail", lambda: FakeGmail())
    client.post("/api/config", json={"roles": ["react"], "locations": ["India"],
                                     "profile": "I'm Asha at NavGurukul. Students learn React and Node."})
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert r["digest"]["drafts"] == {"drafted": 1}
    assert len(wrote) == 1 and wrote[0][1] == "partnership" and wrote[0][2] == "Himalayas"   # one per company, never to a guess
    draft = email.message_from_bytes(base64.urlsafe_b64decode(drafts[0]))
    assert draft["to"] == "careers@zeta.in"
    j = client.get(f"/api/jobs/{wrote[0][0]}").json()
    assert j["stage"] == "Shortlisted" and j["mode"] == "partnership" and j["gmail_draft"] and j["contact"] == "careers@zeta.in"
    digest_mail = email.message_from_bytes(base64.urlsafe_b64decode(sent[0]))
    subj = str(email.header.make_header(email.header.decode_header(digest_mail["subject"])))
    html = [p for p in digest_mail.walk() if p.get_content_type() == "text/html"][0].get_payload(decode=True).decode()
    assert "1 draft ready in Gmail" in subj and "Drafts waiting in your Gmail (1)" in html and "NEW" in html
    assert "Draft saved in your" in html
    # Next run: nothing new, so no email and no second draft for Zeta.
    r = client.post("/api/cron/scout", headers={"Authorization": "Bearer s"}).json()
    assert len(sent) == 1 and len(drafts) == 1 and r["digest"]["drafts"]["drafted"] == 0

def test_auto_drafts_need_profile_ai_and_gmail(api, monkeypatch):
    app, client = api
    monkeypatch.delenv("GEMINI_API_KEY", raising=False); monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    c = app.cfg()
    assert "AI key" in app.drafts_blocked(c)   # an unfilled "About you" no longer blocks: the AI writes it
    monkeypatch.setenv("GEMINI_API_KEY", "g"); monkeypatch.setattr(app, "load_token", lambda: None)
    assert "Gmail" in app.drafts_blocked(c)
    c["auto_draft"] = False
    assert app.drafts_blocked(c) == "turned off in Settings"
    assert client.post("/api/config", json={"auto_draft": "yes"}).status_code == 422

# ---------- "About you" from the website ----------

def _org_site():
    pages = {"/": '<title>NavGurukul</title><p>NavGurukul is a non-profit.</p><a href="/about">About us</a> '
                  '<a href="/programs/software">Our programmes</a> <a href="/blog/x">Blog</a>',
             "/about": "<p>Free residential programme for students from low-income families.</p>",
             "/programs/software": "<p>Students learn JavaScript, React and Node by building projects.</p>"}
    def handler(req):
        if req.url.path == "/robots.txt": return httpx.Response(404)
        body = pages.get(req.url.path)
        return httpx.Response(200, text=body, headers={"content-type": "text/html"}) if body else httpx.Response(404)
    return lambda **kw: RealClient(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k == "headers"})

def test_profile_written_from_website_and_saved(api, monkeypatch):
    app, client = api
    monkeypatch.setattr(app.httpx, "Client", _org_site())
    seen = {}
    def fake_call(system, prompt, client=None):
        seen["system"], seen["prompt"] = system, prompt
        return "I'm Asha, Partnerships Lead at NavGurukul Foundation.\n\nSign off with: Asha, Partnerships Lead, NavGurukul Foundation"
    monkeypatch.setattr(writer, "call", fake_call)
    assert client.post("/api/profile/write", json={"website": "", "name": "Asha", "role": "Lead"}).status_code == 422
    r = client.post("/api/profile/write", json={"website": "navgurukul.org", "name": "Asha", "role": "Partnerships Lead",
                                                "org": "NavGurukul Foundation"}).json()
    assert r["profile"].startswith("I'm Asha") and len(r["pages"]) == 3 and not any("blog" in u for u in r["pages"])
    assert "React and Node" in seen["prompt"] and "Never add numbers" in seen["system"]
    assert client.get("/api/config").json()["profile"].startswith("I'm Asha")

def test_template_profile_is_written_by_ai_before_first_draft(api, monkeypatch):
    app, client = api
    monkeypatch.setattr(app.httpx, "Client", _org_site())
    monkeypatch.setattr(writer, "call", lambda s, p, client=None:
                        "I'm [Your name], [Your role] at NavGurukul Foundation. Students learn React.\n\nSign off with: [Your name], [Your role], NavGurukul Foundation")
    c = app.cfg()
    assert app.profile_is_template(c)
    c2 = app.ensure_profile(c)
    assert "Students learn React" in c2["profile"] and "Students learn React" in app.cfg()["profile"]
    assert not app.profile_is_template(app.cfg())
    calls = []
    monkeypatch.setattr(writer, "call", lambda *a, **k: calls.append(1) or "x")
    app.ensure_profile(app.cfg())   # already written: the AI isn't asked again
    assert calls == []

# ---------- Gmail drafts: a saved draft isn't an email sent ----------

class FakeGmail:
    """Stands in for the Gmail API: keeps drafts in a dict. Sending one from Gmail removes it from drafts."""
    def __init__(self): self.store, self.n, self.calls, self.threads_seen = {}, 0, [], {}
    def users(self): return self
    def execute(self): return self._result
    def _ok(self, result): self._result = result; return self

    class _Drafts:
        def __init__(self, g): self.g = g
        def create(self, userId, body):
            self.g.n += 1; did = f"d{self.g.n}"; self.g.store[did] = body; self.g.calls.append(("create", did))
            return self.g._ok({"id": did, "message": {"id": f"m{self.g.n}", "threadId": f"t{self.g.n}"}})
        def update(self, userId, id, body):
            self.g.calls.append(("update", id))
            if id not in self.g.store:
                err = Exception("not found"); err.resp = type("R", (), {"status": 404})()
                raise err
            self.g.store[id] = body
            return self.g._ok({"id": id})
        def list(self, userId, maxResults=100, pageToken=None):
            return self.g._ok({"drafts": [{"id": d} for d in self.g.store]})

    def drafts(self): return FakeGmail._Drafts(self)

    class _Threads:
        def __init__(self, g): self.g = g
        def get(self, userId, id, format="full", metadataHeaders=None):
            assert format == "metadata"        # the app never asks for what an email says
            msgs = [{"labelIds": labels, "payload": {"headers": [{"name": "From", "value": sender}]}}
                    for sender, labels in self.g.threads_seen.get(id, [])]
            return self.g._ok({"id": id, "messages": msgs})

    def threads(self): return FakeGmail._Threads(self)

def drafts_result(client):
    r = client.post("/api/gmail/check-drafts").json()
    return {k: r[k] for k in ("checked", "sent")}

@pytest.fixture
def gmail_api(api, monkeypatch):
    app, client = api
    fake = FakeGmail()
    monkeypatch.setattr(app, "gmail", lambda interactive=True: fake)
    monkeypatch.setattr(app, "load_token", lambda: json.dumps({"token": "x", "scopes": app.GMAIL_SCOPES}))
    app.update("j1", contact="priya@acme.io", draft="Subject: react roles\n\nHi Priya,\nCan I send profiles?")
    return app, client, fake

def test_saving_a_draft_is_not_emailing(gmail_api):
    app, client, fake = gmail_api
    assert client.post("/api/jobs/j1/gmail").json()["ok"]
    j = app.job("j1")
    assert j["stage"] == "Shortlisted" and j["gmail_draft_id"] == "d1"
    assert app.rows("select * from outreach") == []
    assert app.row("select status from companies where domain='acme.io'") is None

def test_draft_sent_from_gmail_moves_to_emailed(gmail_api):
    app, client, fake = gmail_api
    client.post("/api/jobs/j1/gmail")
    assert drafts_result(client) == {"checked": 1, "sent": 0}
    assert app.job("j1")["stage"] == "Shortlisted"
    del fake.store["d1"]                      # you pressed Send in Gmail
    assert drafts_result(client) == {"checked": 1, "sent": 1}
    assert app.job("j1")["stage"] == "Emailed"
    sent = app.rows("select email,how,subject from outreach")
    assert sent == [{"email": "priya@acme.io", "how": "sent from Gmail", "subject": "react roles"}]
    assert app.row("select status from companies where domain='acme.io'")["status"] == "Contacted"
    assert drafts_result(client) == {"checked": 0, "sent": 0}   # counted once

def test_saving_again_replaces_the_draft(gmail_api):
    app, client, fake = gmail_api
    client.post("/api/jobs/j1/gmail"); client.post("/api/jobs/j1/gmail")
    assert list(fake.store) == ["d1"] and fake.calls == [("create", "d1"), ("update", "d1")]
    del fake.store["d1"]                      # sent; saving again starts a new draft
    client.post("/api/jobs/j1/gmail")
    assert app.job("j1")["gmail_draft_id"] == "d2"

def test_old_drafts_without_an_id_are_left_alone(gmail_api):
    app, client, fake = gmail_api
    with app.db() as c: c.execute("update jobs set gmail_draft='2026-12-01 10:00', stage='Shortlisted' where id='j2'")
    assert drafts_result(client) == {"checked": 0, "sent": 0}
    assert app.job("j2")["stage"] == "Shortlisted"

def test_draft_check_without_gmail_does_nothing(api, monkeypatch):
    app, client = api
    monkeypatch.setattr(app, "load_token", lambda: None)
    with app.db() as c: c.execute("update jobs set gmail_draft_id='d9', stage='Shortlisted' where id='j1'")
    assert drafts_result(client) == {"checked": 0, "sent": 0}

def test_cron_counts_sent_drafts(gmail_api, monkeypatch):
    app, client, fake = gmail_api
    client.post("/api/jobs/j1/gmail"); fake.store.clear()
    monkeypatch.setenv("CRON_SECRET", "s3")
    monkeypatch.setattr(app, "scout", lambda: {"added": 0, "by_source": {}})
    monkeypatch.setattr(app, "send_digest", lambda added, url: {"sent": 0})
    r = client.post("/api/cron/scout", headers={"authorization": "Bearer s3"}).json()
    assert r["gmail_drafts"] == {"checked": 1, "sent": 1} and app.job("j1")["stage"] == "Emailed"


# ---------- replies, bounces and follow-ups ----------

def sent_draft(app, client, fake):
    client.post("/api/jobs/j1/gmail"); fake.store.clear()
    client.post("/api/gmail/check-drafts")
    assert app.job("j1")["stage"] == "Emailed"
    return app.job("j1")["gmail_thread_id"]

def test_reply_in_the_thread_moves_to_replied(gmail_api):
    app, client, fake = gmail_api
    t = sent_draft(app, client, fake)
    fake.threads_seen[t] = [("Me <me@navgurukul.org>", ["SENT"])]
    assert client.post("/api/gmail/check-drafts").json()["replied"] == 0
    fake.threads_seen[t].append(("Priya <priya@acme.io>", ["INBOX", "UNREAD"]))
    assert client.post("/api/gmail/check-drafts").json()["replied"] == 1
    assert app.job("j1")["stage"] == "Replied"
    assert app.row("select status from companies where domain='acme.io'")["status"] == "In conversation"

def test_bounce_is_marked_not_a_reply(gmail_api):
    app, client, fake = gmail_api
    t = sent_draft(app, client, fake)
    fake.threads_seen[t] = [("me@navgurukul.org", ["SENT"]),
                            ("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", ["INBOX"])]
    r = client.post("/api/gmail/check-drafts").json()
    assert r["bounced"] == 1 and r["replied"] == 0
    j = app.job("j1")
    assert j["stage"] == "Emailed" and j["bounced"]
    assert app.row("select status from people where email='priya@acme.io'")["status"] == "Bounced"
    assert not [x for x in client.get("/api/jobs").json() if x["id"] == "j1"][0]["follow_up"]

def test_old_sign_in_asks_to_reconnect_and_keeps_working(gmail_api, monkeypatch):
    app, client, fake = gmail_api
    monkeypatch.setattr(app, "load_token", lambda: json.dumps({"token": "x", "scopes": [app.GMAIL_COMPOSE]}))
    client.post("/api/jobs/j1/gmail"); fake.store.clear()
    r = client.post("/api/gmail/check-drafts").json()
    assert r["sent"] == 1 and r["needs_reconnect"] and app.job("j1")["stage"] == "Emailed"
    assert client.get("/api/summary").json()["gmail_replies"] is False

def test_follow_up_due_after_the_set_days(gmail_api):
    app, client, fake = gmail_api
    sent_draft(app, client, fake)
    j1 = lambda: [x for x in client.get("/api/jobs").json() if x["id"] == "j1"][0]
    assert not j1()["follow_up"]                       # sent today
    with app.db() as c: c.execute("update outreach set sent='2026-01-01 10:00' where job_id='j1'")
    assert j1()["follow_up"] and j1()["emailed_on"] == "2026-01-01"
    assert client.get("/api/summary").json()["follow_ups"] == 1
    client.post("/api/jobs/j1/followed-up")
    assert not j1()["follow_up"] and client.get("/api/summary").json()["follow_ups"] == 0

def test_follow_up_days_setting(api):
    app, client = api
    assert client.post("/api/config", json={"follow_up_days": 7}).json()["follow_up_days"] == 7
    assert client.post("/api/config", json={"follow_up_days": 99}).status_code == 422
    with app.db() as c:
        c.execute("update jobs set stage='Emailed', contact='a@acme.io' where id='j2'")
        c.execute("insert into outreach(id,domain,email,job_id,sent) values('o1','acme.io','a@acme.io','j2','2026-01-01 10:00')")
    client.post("/api/config", json={"follow_up_days": 0})
    assert not [x for x in client.get("/api/jobs").json() if x["id"] == "j2"][0]["follow_up"]


# ---------- emailing a company with no open job ----------

def test_write_email_to_company_without_a_job(api):
    app, client = api
    with app.db() as c:
        c.execute("insert into companies(domain,data,name,about,status) values(?,?,?,?,?)",
                  ("zeta.in", "{}", "Zeta", "Builds tools for rural clinics", "New"))
        for email, score, status in (("hr@zeta.in", 60, ""), ("ceo@zeta.in", 90, "Bounced"), ("ops@zeta.in", 40, "")):
            c.execute("insert into people(email,domain,score,status) values(?,?,?,?)", (email, "zeta.in", score, status))
    j = client.post("/api/companies/zeta.in/email").json()
    assert j["id"] == "co-zeta.in" and j["stage"] == "Shortlisted" and j["mode"] == "collaboration"
    assert j["source"] == writer.COMPANY_SOURCE and j["description"] == "Builds tools for rural clinics"
    assert j["contact"] == "hr@zeta.in", "best person who hasn't bounced"
    assert j["notified"], "kept out of the new-jobs digest"
    assert "co-zeta.in" in {x["id"] for x in client.get("/api/jobs").json()}

    client.post("/api/jobs/co-zeta.in", json={"stage": "Closed"})
    again = client.post("/api/companies/zeta.in/email").json()
    assert again["stage"] == "Shortlisted", "writing again brings it back"
    with app.db() as c:
        assert c.execute("select count(*) n from jobs where domain='zeta.in'").fetchone()["n"] == 1

    assert client.post("/api/companies/nope.io/email").status_code == 404
    with app.db() as c: c.execute("update companies set status='Not interested' where domain='zeta.in'")
    assert client.post("/api/companies/zeta.in/email").status_code == 409

def test_prompt_for_company_without_a_job():
    job = {"title": "Partnership with Zeta", "company": "Zeta", "source": writer.COMPANY_SOURCE,
           "description": "Builds tools for rural clinics", "domain": "zeta.in"}
    p = writer.build_prompt(job, "collaboration", "facts", "pitch")
    assert "no open role" in p and "rural clinics" in p and "zeta.in" in p
    assert "ROLE:" not in p and "Job post" not in p and "Where we saw" not in p
    normal = writer.build_prompt({"title": "SDE", "company": "Acme", "source": "Himalayas"}, "collaboration", "f", "p")
    assert "ROLE: SDE" in normal and "no open role" not in normal


# ---------- finding a company's careers board ----------

def test_boards_in_page():
    page = '''<a href="https://jobs.lever.co/cred">Jobs</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=razorpaysoftware"></script>
      <a href="https://jobs.ashbyhq.com/notion/123">x</a> https://apply.workable.com/zeta/ acme.recruitee.com
      https://jobs.smartrecruiters.com/Visa1 https://notjobs.lever.co/x https://boards.greenhouse.io/embed'''
    assert sources.boards_in(page) == ["greenhouse:razorpaysoftware", "lever:cred", "ashby:notion", "workable:zeta",
                                       "smartrecruiters:Visa1", "recruitee:acme"]
    assert sources.boards_in("") == []

class _Resp:
    def __init__(self, url, text="", status=200, history=(), data=None):
        self.url, self.text, self.status_code, self.history, self._data = url, text, status, list(history), data
        self.headers = {"content-type": "application/json" if data is not None else "text/html"}
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(self.status_code)
    def json(self): return self._data

class _Web:
    """Home page links to /careers, which redirects to the company's Lever board."""
    def __init__(self): self.calls = []
    def get(self, url, **kw):
        self.calls.append(url)
        if url == "https://zeta.in/":
            return _Resp(url, '<a href="/about">About</a><a href="/work-with-us">Careers</a>')
        if url == "https://zeta.in/work-with-us":
            return _Resp("https://jobs.lever.co/zeta", "", history=[_Resp(url, status=301)])
        if url.startswith("https://api.lever.co/v0/postings/zeta"):
            return _Resp(url, data=[{"id": "1", "text": "Dev", "categories": {}}, {"id": "2", "text": "QA", "categories": {}}])
        return _Resp(url, status=404)

def test_find_boards_follows_careers_link(api):
    app, _ = api
    web = _Web()
    assert app.find_boards(web, "https://www.zeta.in/about") == ["lever:zeta"]
    assert web.calls[:2] == ["https://zeta.in/", "https://zeta.in/work-with-us"], "careers link tried first"
    assert app.check_board(web, "lever:zeta") == 2
    assert app.check_board(web, "lever:nobody") is None
    assert app.find_boards(web, "jobs.lever.co/cred") == ["lever:cred"]
    assert app.find_boards(web, "linkedin.com/company/x") == [] and app.find_boards(web, "127.0.0.1") == []

def test_find_boards_endpoint(api, monkeypatch):
    app, client = api
    monkeypatch.setattr(app.httpx, "Client", lambda **kw: _Ctx(_Web()))
    r = client.post("/api/boards/find", json={"websites": "zeta.in\nquiet.io"}).json()
    assert r["results"] == [{"website": "zeta.in", "boards": [{"board": "lever:zeta", "jobs": 2}]},
                            {"website": "quiet.io", "boards": []}]
    assert client.post("/api/boards/find", json={"websites": " "}).status_code == 422
    assert client.post("/api/boards/find", json={"websites": "\n".join(f"a{i}.com" for i in range(16))}).status_code == 422

class _Ctx:
    def __init__(self, web): self.web = web
    def __enter__(self): return self.web
    def __exit__(self, *a): return False

# ---------- google sheet ----------

class FakeSheet:
    """Stands in for the Sheets API values() calls the sync makes."""
    def __init__(self, cells=None): self.cells = cells or []
    def values(self): return self
    def _run(self, result): return type("R", (), {"execute": lambda _s: result})()
    def get(self, spreadsheetId, range):
        if range.endswith("A1:Z1"): return self._run({"values": self.cells[:1]} if self.cells else {})
        return self._run({"values": [[r[10]] if len(r) > 10 else [] for r in self.cells]})
    def update(self, spreadsheetId, range, valueInputOption, body):
        self.cells[0:1] = body["values"]; return self._run({})
    def append(self, spreadsheetId, range, valueInputOption, insertDataOption, body):
        self.cells += body["values"]; return self._run({})

def test_sheet_sync(api, monkeypatch):
    app, client = api
    import googleapiclient.discovery, sheet
    fake = FakeSheet()
    monkeypatch.setattr(googleapiclient.discovery, "build",
                        lambda *a, **k: type("S", (), {"spreadsheets": lambda _s: fake})())
    monkeypatch.setattr(app, "google_credentials", lambda interactive=True: None)
    with app.db() as c:
        c.execute("delete from jobs")
        for i, (city, exp) in enumerate([("Pune", "0"), ("Bengaluru", ""), ("Pune", "5")]):
            c.execute("""insert into jobs(id,title,company,url,source,region,city,exp_min,contact,stage)
                         values(?,?,?,?,?,?,?,?,?,?)""", (f"s{i}", f"Dev {i}", "Acme", f"https://x/{i}", "Lever",
                                                         "India", city, exp, "hr@acme.io" if i == 0 else "", "Found"))
    assert app.sync_sheet()["needs_reconnect"]          # signed in before the Sheets permission existed
    app.save_token(json.dumps({"scopes": app.GMAIL_SCOPES}))
    assert sheet.sheet_id(app.cfg()["sheet_url"]) == "1zwSVYbvvGoL1bLykM0GdRmCsGhb4DLcTICyamLlFDB0"
    assert client.post("/api/sheet/sync").json() == {"added": 2, "waiting": 0}   # the 5-year job doesn't fit
    assert fake.cells[0] == sheet.COLUMNS
    assert fake.cells[1][:5] == ["Acme", "Dev 0", "", "hr@acme.io", "New"] and fake.cells[1][10] == "https://x/0"
    del fake.cells[1]                                    # a row deleted in the sheet stays deleted
    assert app.sync_sheet() == {"added": 0}
    with app.db() as c:                                  # a job already in the sheet isn't added twice
        c.execute("insert into jobs(id,title,company,url,source,region,exp_min) values('s9','Dev','B','https://x/1','Lever','India','')")
    assert app.sync_sheet() == {"added": 0, "waiting": 0} and len(fake.cells) == 2
    assert client.post("/api/config", json={"sheet_tab": "Ashwini"}).json()["sheet_tab"] == "Ashwini"

def test_sheet_never_shows_a_guessed_email():
    import sheet
    guess = [{"email": "careers@acme.io", "kind": "guess"}, {"email": "ravi@acme.io", "kind": "hr person"}]
    assert sheet.best_email({"contact": "careers@acme.io", "contacts": json.dumps(guess)}) == "ravi@acme.io"
    assert sheet.best_email({"contact": "careers@acme.io", "contacts": json.dumps(guess[:1])}) == ""
    assert sheet.best_email({"contact": "hr@acme.io", "contacts": "[]"}) == "hr@acme.io"

def test_company_name_tidied():
    assert sources.company_name("Rubrik Job Board") == "Rubrik" and sources.company_name("atlan") == "Atlan"
    assert sources.company_name("HackerRank Careers") == "HackerRank" and sources.company_name("iZooto") == "iZooto"

def test_board_skips_titles_before_reading():
    seen = []
    payload = {"jobs": [{"id": 1, "title": "React Developer", "content": "x"}, {"id": 2, "title": "Sales Lead", "content": "y"}]}
    jobs = list(sources.greenhouse(lambda u: payload, "acme", keep=lambda t: seen.append(t) or "React" in t))
    assert [j["title"] for j in jobs] == ["React Developer"] and seen == ["React Developer", "Sales Lead"]
    assert len(list(sources.greenhouse(lambda u: payload, "acme"))) == 2   # no keep: every job (Check sites)
