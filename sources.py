"""Job sources. Every source is a free public API; Adzuna is optional and needs a free key.

Each fetcher yields dicts with: id, title, company, url, source, description, location, website.
`website` is the company's own site when the source gives one (used to find contacts).
"""
import os, re, html
from urllib.parse import quote

UA = {"User-Agent": "OpportunityScout/1.0 (NavGurukul placements; contact via repo)"}

def clean(h, limit=6000):
    text = re.sub(r"<(br|/p|/li|/div|/h\d)[^>]*>", "\n", html.unescape(h or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:limit]

def _job(id, title, company, url, source, description="", location="", website=""):
    return {"id": id, "title": (title or "").strip(), "company": (company or "").strip(),
            "url": url or "", "source": source, "description": clean(description),
            "location": (location or "").strip(), "website": website or ""}

# ---------- aggregators (search across many companies) ----------

def himalayas(get, roles, locations):
    for offset in (0, 100, 200):
        data = get(f"https://himalayas.app/jobs/api?limit=100&offset={offset}") or {}
        for j in data.get("jobs", []):
            loc = ", ".join(j.get("locationRestrictions") or []) or "Remote (worldwide)"
            yield _job("him-" + str(j.get("guid")), j.get("title"), j.get("companyName"),
                       j.get("applicationLink"), "Himalayas", j.get("description"), loc)
        if len(data.get("jobs", [])) < 100: break

def remotive(get, roles, locations):
    for role in roles:
        for j in (get(f"https://remotive.com/api/remote-jobs?search={quote(role)}&limit=50") or {}).get("jobs", []):
            yield _job(f"rem-{j.get('id')}", j.get("title"), j.get("company_name"), j.get("url"),
                       "Remotive", j.get("description"), j.get("candidate_required_location") or "Remote")

def arbeitnow(get, roles, locations):
    for page in (1, 2, 3):
        data = (get(f"https://www.arbeitnow.com/api/job-board-api?page={page}") or {}).get("data", [])
        for j in data:
            loc = j.get("location") or ""
            if j.get("remote"): loc = (loc + ", Remote").strip(", ")
            yield _job("arb-" + str(j.get("slug")), j.get("title"), j.get("company_name"), j.get("url"),
                       "Arbeitnow", j.get("description"), loc)
        if not data: break

def remoteok(get, roles, locations):
    # RemoteOK asks that you link back to them; the posting URL points to remoteok.com.
    data = get("https://remoteok.com/api") or []
    for j in data[1:] if isinstance(data, list) else []:
        if not isinstance(j, dict) or not j.get("id"): continue
        yield _job(f"rok-{j['id']}", j.get("position"), j.get("company"), j.get("url"), "RemoteOK",
                   j.get("description"), j.get("location") or "Remote")

def jobicy(get, roles, locations):
    for role in roles:
        tag = quote(role.replace(" ", "-"))
        for j in (get(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={tag}") or {}).get("jobs", []):
            yield _job(f"jcy-{j.get('id')}", j.get("jobTitle"), j.get("companyName"), j.get("url"), "Jobicy",
                       j.get("jobDescription"), j.get("jobGeo") or "Remote")

def themuse(get, roles, locations):
    locs = [l for l in locations if l.lower() != "remote"] or [""]
    if any(l.lower() == "remote" for l in locations): locs.append("Flexible / Remote")
    for loc in locs:
        q = "&location=" + quote(loc) if loc else ""
        for page in (0, 1):
            for j in (get(f"https://www.themuse.com/api/public/jobs?category=Software%20Engineering&page={page}{q}") or {}).get("results", []):
                yield _job(f"muse-{j.get('id')}", j.get("name"), (j.get("company") or {}).get("name"),
                           (j.get("refs") or {}).get("landing_page"), "The Muse", j.get("contents"),
                           ", ".join(l.get("name", "") for l in j.get("locations") or []))

def adzuna(get, roles, locations):
    """Strong for India. Free key: https://developer.adzuna.com (set ADZUNA_APP_ID / ADZUNA_APP_KEY)."""
    app_id, key = os.getenv("ADZUNA_APP_ID"), os.getenv("ADZUNA_APP_KEY")
    if not (app_id and key): return
    country = os.getenv("ADZUNA_COUNTRY", "in")
    wheres = [l for l in locations if l.lower() not in ("remote", "india", "anywhere")] or [""]
    for role in roles:
        for where in wheres:
            url = (f"https://api.adzuna.com/v1/api/jobs/{country}/search/1?app_id={app_id}&app_key={key}"
                   f"&results_per_page=50&what={quote(role)}&content-type=application/json"
                   + (f"&where={quote(where)}" if where else ""))
            for j in (get(url) or {}).get("results", []):
                yield _job(f"adz-{j.get('id')}", j.get("title"), (j.get("company") or {}).get("display_name"),
                           j.get("redirect_url"), "Adzuna", j.get("description"),
                           (j.get("location") or {}).get("display_name", ""))

AGGREGATORS = {"himalayas": himalayas, "remotive": remotive, "arbeitnow": arbeitnow,
               "remoteok": remoteok, "jobicy": jobicy, "themuse": themuse, "adzuna": adzuna}

# ---------- company career boards (one company each) ----------
# Add lines like "greenhouse:razorpay" in Settings. The slug is the bit in the board's URL.

def greenhouse(get, slug):
    for j in (get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true") or {}).get("jobs", []):
        yield _job(f"gh-{j.get('id')}", j.get("title"), slug, j.get("absolute_url"), "Greenhouse",
                   j.get("content"), (j.get("location") or {}).get("name", ""))

def lever(get, slug):
    data = get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    for j in data if isinstance(data, list) else []:
        yield _job(f"lv-{j.get('id')}", j.get("text"), slug, j.get("hostedUrl"), "Lever",
                   j.get("descriptionPlain") or j.get("description"), (j.get("categories") or {}).get("location", ""))

def ashby(get, slug):
    for j in (get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}") or {}).get("jobs", []):
        loc = j.get("location") or ""
        if j.get("isRemote"): loc = (loc + ", Remote").strip(", ")
        yield _job(f"ash-{j.get('id')}", j.get("title"), slug, j.get("jobUrl"), "Ashby",
                   j.get("descriptionPlain") or j.get("descriptionHtml"), loc)

def workable(get, slug):
    data = get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true") or {}
    for j in data.get("jobs", []):
        loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        if j.get("telecommuting"): loc = (loc + ", Remote").strip(", ")
        yield _job(f"wk-{j.get('shortcode')}", j.get("title"), data.get("name") or slug, j.get("url"),
                   "Workable", j.get("description"), loc)

def smartrecruiters(get, slug):
    for j in (get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100") or {}).get("content", []):
        l = j.get("location") or {}
        loc = ", ".join(x for x in (l.get("city"), l.get("country")) if x) + (", Remote" if l.get("remote") else "")
        yield _job(f"sr-{j.get('id')}", j.get("name"), (j.get("company") or {}).get("name") or slug,
                   f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", "SmartRecruiters", "", loc.strip(", "))

def recruitee(get, slug):
    for j in (get(f"https://{slug}.recruitee.com/api/offers/") or {}).get("offers", []):
        yield _job(f"rct-{j.get('id')}", j.get("title"), j.get("company_name") or slug, j.get("careers_url"),
                   "Recruitee", j.get("description"), j.get("location") or "",
                   website=f"https://{slug}.recruitee.com")

BOARDS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable,
          "smartrecruiters": smartrecruiters, "recruitee": recruitee}

# ---------- matching ----------



def role_match(title, roles):
    t = (title or "").lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(r.lower()) + r"(?![a-z0-9])", t) for r in roles)

def location_match(location, locations):
    """Empty `locations` means anywhere. 'Remote' matches remote/worldwide postings.
    A posting with no location at all is kept, since many boards leave it blank."""
    if not locations: return True
    loc = (location or "").lower()
    if not loc: return True
    for want in (l.lower().strip() for l in locations):
        if want == "remote":
            # "Remote - US only" is not open to you; only open-to-all remote counts here.
            # Region-limited remote roles still match through your other locations (e.g. "India").
            if any(w in loc for w in ("anywhere", "worldwide", "global")): return True
            if re.sub(r"[^a-z ]", " ", loc).split() in (["remote"], ["fully", "remote"], ["remote", "first"]): return True
        elif want in loc:
            return True
    return False
