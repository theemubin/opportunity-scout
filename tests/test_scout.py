"""Offline tests: every network call goes to a fake transport. Run with: python -m pytest -q"""
import json, sys
from pathlib import Path
import httpx, pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sources, contacts, writer
RealClient = httpx.Client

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

# ---------- app ----------

@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_EVERY_HOURS", "0")
    import app
    monkeypatch.setattr(app, "DB", str(tmp_path / "t.db")); monkeypatch.setattr(app, "CFG", tmp_path / "c.json")
    monkeypatch.setattr(app, "HERE", tmp_path)
    app.migrate()
    from fastapi.testclient import TestClient
    with app.db() as c:
        for i in (1, 2):
            c.execute("insert into jobs(id,title,company,url,source,description,domain) values(?,?,?,?,?,?,?)",
                      (f"j{i}", f"React Dev {i}", "Acme", "https://x", "Test", "", "acme.io"))
    return app, TestClient(app.app)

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
