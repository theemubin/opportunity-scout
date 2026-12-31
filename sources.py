"""Job sources. Every source is a free public API; Adzuna is optional and needs a free key.

Each fetcher yields dicts with: id, title, company, url, source, description, location, website,
salary, posted (YYYY-MM-DD), job_type, level, category.
`website` is the company's own site when the source gives one (used to find contacts).
"""
import os, re, html
from datetime import datetime, timezone
from urllib.parse import quote

UA = {"User-Agent": "OpportunityScout/1.0 (NavGurukul placements; contact via repo)"}

def clean(h, limit=6000):
    text = re.sub(r"<(br|/p|/li|/div|/h\d)[^>]*>", "\n", html.unescape(h or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:limit]

def _text(v):
    if isinstance(v, (list, tuple)): v = ", ".join(str(x) for x in v if x)
    if isinstance(v, dict): v = v.get("label") or v.get("name") or ""
    return str(v or "").strip()

def company_name(name):
    """ "Rubrik Job Board" -> "Rubrik"; a board's lowercase address name ("atlan") -> "Atlan"."""
    name = re.sub(r"\s*[-|]?\s*\b(job board|careers?( page)?|jobs)\s*$", "", (name or "").strip(), flags=re.I).strip()
    return name[:1].upper() + name[1:] if name.islower() else name

def _job(id, title, company, url, source, description="", location="", website="",
         salary="", posted="", job_type="", level="", category=""):
    return {"id": id, "title": (title or "").strip(), "company": company_name(company),
            "url": url or "", "source": source, "description": clean(description),
            "location": re.sub(r"(,\s*)+", ", ", (location or "")).strip(" ,"), "website": website or "",
            "salary": _text(salary), "posted": day(posted), "job_type": _text(job_type).replace("_", " "),
            "level": _text(level), "category": _text(category),
            "region": region(location, clean(description)), "city": india_city(location),
            **experience(title, description, _text(level))}

# ---------- India or not ----------

INDIA = "India"
OPEN_TO_INDIA = "Remote, open to India"
REMOTE_UNKNOWN = "Remote, region not said"
ABROAD = "Outside India"
INDIA_FIT = (INDIA, OPEN_TO_INDIA)

# Each city's usual name, then other spellings. The first name is the one shown and filtered on.
CITIES = [
    ("Bengaluru", "bangalore", "bengaluru", "blr"), ("Mumbai", "mumbai", "bombay", "navi mumbai", "thane"),
    ("Pune", "pune", "pimpri", "chinchwad", "hinjewadi"), ("Hyderabad", "hyderabad", "secunderabad", "hitec city"),
    ("Chennai", "chennai", "madras"), ("Delhi", "delhi", "new delhi", "delhi ncr", "ncr"),
    ("Gurugram", "gurugram", "gurgaon"), ("Noida", "noida", "greater noida"), ("Faridabad", "faridabad"),
    ("Ghaziabad", "ghaziabad"), ("Kolkata", "kolkata", "calcutta"), ("Ahmedabad", "ahmedabad"),
    ("Gandhinagar", "gandhinagar", "gift city"), ("Surat", "surat"), ("Vadodara", "vadodara", "baroda"),
    ("Rajkot", "rajkot"), ("Jaipur", "jaipur"), ("Jodhpur", "jodhpur"), ("Udaipur", "udaipur"),
    ("Indore", "indore"), ("Bhopal", "bhopal"), ("Nagpur", "nagpur"), ("Nashik", "nashik"),
    ("Aurangabad", "aurangabad", "chhatrapati sambhajinagar"), ("Kolhapur", "kolhapur"),
    ("Lucknow", "lucknow"), ("Kanpur", "kanpur"), ("Varanasi", "varanasi"), ("Prayagraj", "prayagraj", "allahabad"),
    ("Agra", "agra"), ("Dehradun", "dehradun"), ("Chandigarh", "chandigarh"), ("Mohali", "mohali"),
    ("Panchkula", "panchkula"), ("Ludhiana", "ludhiana"), ("Amritsar", "amritsar"), ("Jalandhar", "jalandhar"),
    ("Kochi", "kochi", "cochin", "ernakulam", "kakkanad"), ("Thiruvananthapuram", "thiruvananthapuram", "trivandrum", "technopark"),
    ("Kozhikode", "kozhikode", "calicut"), ("Thrissur", "thrissur"), ("Coimbatore", "coimbatore"),
    ("Madurai", "madurai"), ("Tiruchirappalli", "tiruchirappalli", "trichy"),
    ("Mysuru", "mysuru", "mysore"), ("Mangaluru", "mangaluru", "mangalore"), ("Hubballi", "hubballi", "hubli", "dharwad"),
    ("Belagavi", "belagavi", "belgaum"), ("Visakhapatnam", "visakhapatnam", "vizag"), ("Vijayawada", "vijayawada"),
    ("Guntur", "guntur"), ("Tirupati", "tirupati"), ("Warangal", "warangal"), ("Bhubaneswar", "bhubaneswar"),
    ("Cuttack", "cuttack"), ("Patna", "patna"), ("Ranchi", "ranchi"), ("Jamshedpur", "jamshedpur"),
    ("Raipur", "raipur"), ("Bhilai", "bhilai"), ("Guwahati", "guwahati"), ("Shillong", "shillong"),
    ("Goa", "goa", "panaji", "margao"), ("Jammu", "jammu"), ("Srinagar", "srinagar"), ("Puducherry", "puducherry", "pondicherry"),
    ("Dharamshala", "dharamshala", "dharamsala"), ("Shimla", "shimla"), ("Siliguri", "siliguri"), ("Durgapur", "durgapur"),
]
_STATES = ("karnataka", "maharashtra", "telangana", "tamil nadu", "kerala", "gujarat", "rajasthan", "uttar pradesh",
           "west bengal", "haryana", "punjab", "madhya pradesh", "andhra pradesh", "odisha", "bihar", "jharkhand",
           "chhattisgarh", "assam", "uttarakhand", "himachal pradesh")
_CITY_OF = {alias: name for name, *aliases in CITIES for alias in aliases}
_CITY_RX = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _CITY_OF), key=len, reverse=True)) + r")\b", re.I)
_INDIA_PLACES = re.compile(r"\b(india|indian|bharat|" + "|".join(_STATES) + r")\b|" + _CITY_RX.pattern, re.I)

def india_city(location):
    """The Indian city a job is in ("Bengaluru"), from its location; '' when none is named.
    Several cities ("Pune / Bengaluru") come back joined: "Pune, Bengaluru"."""
    found = [_CITY_OF[m.group(1).lower()] for m in _CITY_RX.finditer(location or "")]
    # "Delhi NCR, Gurugram" shows as Delhi and Gurugram, once each.
    return ", ".join(dict.fromkeys(found))

_OPEN_WORLD = re.compile(r"\b(anywhere|worldwide|world ?wide|global(ly)?|international|apac|asia|"
                         r"asia[- ]pacific|south asia|emea and apac|all countries|any country|any timezone)\b", re.I)
_REMOTE = re.compile(r"\bremote|work from home|wfh|distributed\b", re.I)
_INDIA_IN_POST = re.compile(r"\b(based in|located in|from|within|candidates in|residents? of|hiring in|"
                            r"open to)\s+(?:\w+\s+){0,3}india\b|\bindia[- ]based\b|\bIST\b|\bindian standard time\b", re.I)

def region(location, description=""):
    """Is the job in India, or open to people in India? Returns one of:
    India                   - the location names India or an Indian city/state
    Remote, open to India   - remote and open worldwide/APAC, or the post says it hires in India
    Remote, region not said - remote, but the post doesn't say where from (check before applying)
    Outside India           - the location is somewhere else ("Berlin", "Remote - US only")"""
    loc = location or ""
    if _INDIA_PLACES.search(loc): return INDIA
    remote = not loc.strip() or bool(_REMOTE.search(loc))
    if _OPEN_WORLD.search(loc): return OPEN_TO_INDIA
    if remote and _INDIA_IN_POST.search(description or ""): return OPEN_TO_INDIA
    if remote:
        # "Remote" plus another place ("Remote - US", "Remote, Germany") is limited to that place.
        rest = re.sub(r"[^a-z ]", " ", _REMOTE.sub(" ", loc.lower())).split()
        rest = [w for w in rest if w not in ("fully", "first", "only", "friendly", "ok", "optional", "hybrid")]
        return ABROAD if rest else REMOTE_UNKNOWN
    return ABROAD

# ---------- experience ----------

_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15}
_N = r"(\d{1,2}(?:\.\d)?|" + "|".join(_WORDS) + r")"
_YRS = r"\s*(?:\(\s*\d+\s*\)\s*)?(?:years?|yrs?)\b"
_EXP_NEAR = re.compile(r"experien|\bexp\b|of (?:professional|relevant|hands[- ]on|industry|work|commercial|"
                       r"production|full[- ]time|software|engineering|development)|working (?:with|in|as|on)|"
                       r"track record|background in", re.I)
_YEAR_PATTERNS = [  # (regex, kind)
    (re.compile(_N + r"\s*\+?\s*(?:-|–|—|~|to)\s*" + _N + r"\s*\+?" + _YRS, re.I), "range"),
    (re.compile(r"(?:at least|minimum(?: of)?|min\.?|over|more than)\s*" + _N + r"\s*\+?" + _YRS, re.I), "plus"),
    (re.compile(_N + r"\s*\+" + _YRS + r"|" + _N + _YRS + r"\s*(?:\+|or more|and above|plus)", re.I), "plus"),
    (re.compile(_N + r"\s*\+?" + _YRS, re.I), "single"),
]
_MONTHS = re.compile(_N + r"\s*(?:\+|-\s*\d+)?\s*months?\b", re.I)
_LABEL = re.compile(r"\b(?:experience|exp)\.?\s*(?:required|needed|level)?\s*[:\-]\s*" + _N +
                    r"\s*(?:(?:-|–|—|~|to)\s*" + _N + r")?\s*(\+)?", re.I)
_FRESHER = re.compile(r"\bfreshers?\b|no (?:prior |previous |professional |work )?experience (?:is )?"
                      r"(?:required|needed|necessary)|(?:recent|fresh|new) (?:college )?grad(?:uate)?s?\b|"
                      r"entry[- ]level|0\s*(?:-|–|to)\s*1\s*(?:years?|yrs?)", re.I)
_TITLE_RULES = [  # checked against the job title, first match wins
    (re.compile(r"\b(intern(ship)?|trainee|apprentice|fresher|graduate|entry[- ]level|new grad)\b", re.I), 0, 1),
    (re.compile(r"\b(junior|jr\.?)\b", re.I), 0, 2),
    (re.compile(r"\b(senior|sr\.?|lead|principal|staff|architect|head|director|manager|vp)\b", re.I), 5, None),
    (re.compile(r"\bmid(-| )?(level|senior)?\b", re.I), 2, 5),
]
_LEVEL_RULES = [  # checked against the job site's own level field
    (re.compile(r"intern|entry|graduate|fresher|student|trainee|no experience", re.I), 0, 1),
    (re.compile(r"junior|associate", re.I), 0, 2),
    (re.compile(r"mid|intermediate|experienced", re.I), 2, 5),
    (re.compile(r"senior|lead|expert|principal|director|executive|manager", re.I), 5, None),
]

def _num(v):
    v = v.lower()
    return _WORDS[v] if v in _WORDS else int(float(v))

def _years_in(text):
    """The years of experience a post asks for, as (low, high or None), or None if it never says.
    A year count only counts when the word experience (or similar) is close by, so "founded 10 years
    ago" is ignored. With several counts ("3+ years Python, 1+ year AWS") the biggest low wins."""
    best = None
    for m in _LABEL.finditer(text):
        lo, hi = _num(m.group(1)), (_num(m.group(2)) if m.group(2) else None)
        best = max(best or (lo, hi), (lo, hi), key=lambda x: x[0])
    taken = []
    for rx, kind in _YEAR_PATTERNS:
        for m in rx.finditer(text):
            if any(a <= m.start() < b for a, b in taken): continue
            near = text[max(0, m.start() - 50): m.end() + 80]
            if not _EXP_NEAR.search(near) or re.search(r"\bold\b|\bago\b|in business|of age", text[m.end(): m.end() + 20], re.I):
                continue
            nums = [_num(g) for g in m.groups() if g]
            lo, hi = nums[0], (nums[1] if kind == "range" and len(nums) > 1 else None)
            if lo > 20 or (hi is not None and (hi < lo or hi > 25)): continue
            taken.append((m.start(), m.end()))
            if best is None or lo > best[0]: best = (lo, hi)
    if best is None:
        for m in _MONTHS.finditer(text):
            if _EXP_NEAR.search(text[max(0, m.start() - 50): m.end() + 80]) and _num(m.group(1)) < 12:
                return (0, 1)
    return best

def _years_text(lo, hi):
    if lo == 0: return f"Fresher (0–{hi if hi is not None else 1} yrs)"
    return f"{lo}–{hi} yrs" if hi is not None else f"{lo}+ yrs"

def experience(title, description="", level=""):
    """How much experience a job asks for.
    Returns exp_min ('' when unknown, else the minimum years as text) and experience (what to show).
    Order of trust: years written in the post, then words like "freshers" in the post, then the job
    title (Intern, Junior, Senior…), then the job site's own level field. Guesses say so."""
    text = f"{title or ''}\n{description or ''}"
    years = _years_in(text)
    if years:
        lo, hi = years
        return {"exp_min": str(lo), "experience": _years_text(lo, hi)}
    if _FRESHER.search(text):
        return {"exp_min": "0", "experience": "Fresher (0–1 yrs)"}
    for rules, field, why in ((_TITLE_RULES, title or "", "title"), (_LEVEL_RULES, level or "", "level")):
        hits = [(lo, hi) for rx, lo, hi in rules if rx.search(field)]
        if hits:
            lo, hi = min(hits)  # a site listing "Entry-level, Mid-level" is open to the lowest
            return {"exp_min": str(lo), "experience": f"{_years_text(lo, hi)}, guessed from {why}"}
    return {"exp_min": "", "experience": ""}

def day(v):
    """Any date the APIs use (ISO text, epoch seconds or milliseconds) as YYYY-MM-DD, or ''."""
    if v in (None, "", 0): return ""
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc).strftime("%Y-%m-%d")
        return datetime.fromisoformat(str(v).strip().replace("Z", "+00:00").replace(" UTC", "")[:25]).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        m = re.match(r"\d{4}-\d{2}-\d{2}", str(v))
        return m.group(0) if m else ""

SYMBOL = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}

def money(lo, hi, currency="", period=""):
    """'₹6,00,000 to ₹9,00,000 a year' style text; '' when the post has no salary."""
    def num(x):
        try: x = float(x)
        except (TypeError, ValueError): return 0
        return x if x > 0 else 0
    lo, hi = num(lo), num(hi)
    if not (lo or hi): return ""
    cur = (currency or "").upper()
    sym = SYMBOL.get(cur, cur + " " if cur else "")
    fmt = lambda x: f"{sym}{x:,.0f}"
    text = f"{fmt(lo)} to {fmt(hi)}" if lo and hi and lo != hi else fmt(lo or hi)
    m = re.search(r"year|annual|month|hour|week|day", (period or "").lower())
    per = {"year": "a year", "annual": "a year", "month": "a month", "hour": "an hour",
           "week": "a week", "day": "a day"}[m.group(0)] if m else ""
    return f"{text} {per}".strip()

# ---------- aggregators (search across many companies) ----------

def himalayas_id(guid):
    """'https://himalayas.app/companies/acme/jobs/dev' -> 'him-acme-jobs-dev' (ids must not contain '/')."""
    return "him-" + re.sub(r"[^A-Za-z0-9_.-]+", "-", str(guid or "").replace("https://himalayas.app/companies/", "")).strip("-")

def himalayas(get, roles, locations):
    countries = [l for l in locations if l.lower() not in ("remote", "anywhere")]
    for role in roles:
        for country in countries or [""]:
            q = f"https://himalayas.app/jobs/api/search?q={quote(role)}" + (f"&country={quote(country)}" if country else "")
            for j in (get(q) or {}).get("jobs", []):
                restrictions = j.get("locationRestrictions") or []
                loc = ", ".join(restrictions[:4]) + (f" +{len(restrictions) - 4} more" if len(restrictions) > 4 else "")
                yield _job(himalayas_id(j.get("guid")), j.get("title"), j.get("companyName"),
                           j.get("applicationLink") or j.get("guid"), "Himalayas", j.get("description"),
                           loc or "Remote (worldwide)",
                           salary=money(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod")),
                           posted=j.get("pubDate"), job_type=j.get("employmentType"), level=j.get("seniority"),
                           category=(j.get("categories") or [])[:3])

def remotive(get, roles, locations):
    for role in roles:
        for j in (get(f"https://remotive.com/api/remote-jobs?search={quote(role)}&limit=50") or {}).get("jobs", []):
            yield _job(f"rem-{j.get('id')}", j.get("title"), j.get("company_name"), j.get("url"),
                       "Remotive", j.get("description"), j.get("candidate_required_location") or "Remote",
                       salary=j.get("salary"), posted=j.get("publication_date"), job_type=j.get("job_type"),
                       category=j.get("category"))

def arbeitnow(get, roles, locations):
    for page in (1, 2, 3):
        data = (get(f"https://www.arbeitnow.com/api/job-board-api?page={page}") or {}).get("data", [])
        for j in data:
            loc = j.get("location") or ""
            if j.get("remote"): loc = (loc + ", Remote").strip(", ")
            yield _job("arb-" + str(j.get("slug")), j.get("title"), j.get("company_name"), j.get("url"),
                       "Arbeitnow", j.get("description"), loc, posted=j.get("created_at"),
                       job_type=j.get("job_types"), category=j.get("tags"))
        if not data: break

def remoteok(get, roles, locations):
    # RemoteOK asks that you link back to them; the posting URL points to remoteok.com.
    seen = set()
    for tag in [quote(r.replace(" ", "-")) for r in roles] or [""]:
        data = get("https://remoteok.com/api" + (f"?tag={tag}" if tag else "")) or []
        for j in data[1:] if isinstance(data, list) else []:
            if not isinstance(j, dict) or not j.get("id") or j["id"] in seen: continue
            seen.add(j["id"])
            yield from _remoteok_job(j)

def _remoteok_job(j):
    yield _job(f"rok-{j['id']}", j.get("position"), j.get("company"), j.get("url"), "RemoteOK",
               j.get("description"), j.get("location") or "Remote",
               salary=money(j.get("salary_min"), j.get("salary_max"), "USD", "year"),
               posted=j.get("date") or j.get("epoch"), category=(j.get("tags") or [])[:4])

def jobicy(get, roles, locations):
    for role in roles:
        tag = quote(role.replace(" ", "-"))
        for j in (get(f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={tag}") or {}).get("jobs", []):
            yield _job(f"jcy-{j.get('id')}", j.get("jobTitle"), j.get("companyName"), j.get("url"), "Jobicy",
                       j.get("jobDescription"), j.get("jobGeo") or "Remote",
                       salary=money(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod")),
                       posted=j.get("pubDate"), job_type=j.get("jobType"), level=j.get("jobLevel"),
                       category=j.get("jobIndustry"))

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
                           (j.get("location") or {}).get("display_name", ""),
                           salary=money(j.get("salary_min"), j.get("salary_max"),
                                        {"in": "INR", "gb": "GBP", "us": "USD"}.get(country, ""), "year"),
                           posted=j.get("created"),
                           job_type=" ".join(x for x in (j.get("contract_time"), j.get("contract_type")) if x),
                           category=(j.get("category") or {}).get("label"))

AGGREGATORS = {"himalayas": himalayas, "remotive": remotive, "arbeitnow": arbeitnow,
               "remoteok": remoteok, "jobicy": jobicy, "adzuna": adzuna}
OFF_BY_DEFAULT = {"remotive"}

# What each site is, for the "Test job sites" page.
ABOUT = {
    "himalayas": ("Himalayas", "https://himalayas.app", "Remote jobs worldwide, searchable by country"),
    "remotive": ("Remotive", "https://remotive.com", "Free API now returns only ~12 jobs and ignores search; off by default"),
    "arbeitnow": ("Arbeitnow", "https://www.arbeitnow.com", "Mostly Germany and Europe"),
    "remoteok": ("RemoteOK", "https://remoteok.com", "Remote jobs, searched by tag; mostly US"),
    "jobicy": ("Jobicy", "https://jobicy.com", "Remote jobs by tag"),
    "adzuna": ("Adzuna", "https://www.adzuna.in", "Indian job market (needs a free key)"),
}

# ---------- company career boards (one company each) ----------
# Each takes keep(title): jobs whose title it turns down are skipped before their description is read,
# which is most of the work on a big board (thousands of jobs, a few matching).
# Add lines like "greenhouse:razorpay" in Settings. The slug is the bit in the board's URL.

def greenhouse(get, slug, keep=None):
    for j in (get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true") or {}).get("jobs", []):
        if keep and not keep(j.get("title")): continue
        yield _job(f"gh-{j.get('id')}", j.get("title"), j.get("company_name") or slug, j.get("absolute_url"),
                   "Greenhouse", j.get("content"), (j.get("location") or {}).get("name", ""),
                   posted=j.get("first_published") or j.get("updated_at"),
                   category=[d.get("name") for d in j.get("departments") or []])

def lever(get, slug, keep=None):
    data = get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    for j in data if isinstance(data, list) else []:
        if keep and not keep(j.get("text")): continue
        cats, pay = j.get("categories") or {}, j.get("salaryRange") or {}
        yield _job(f"lv-{j.get('id')}", j.get("text"), slug, j.get("hostedUrl"), "Lever",
                   j.get("descriptionPlain") or j.get("description"), cats.get("location", ""),
                   salary=money(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval")),
                   posted=j.get("createdAt"), job_type=cats.get("commitment"),
                   category=[cats.get("department"), cats.get("team")])

def ashby(get, slug, keep=None):
    for j in (get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true") or {}).get("jobs", []):
        if keep and not keep(j.get("title")): continue
        loc = j.get("location") or ""
        if j.get("isRemote"): loc = (loc + ", Remote").strip(", ")
        yield _job(f"ash-{j.get('id')}", j.get("title"), slug, j.get("jobUrl"), "Ashby",
                   j.get("descriptionPlain") or j.get("descriptionHtml"), loc,
                   salary=(j.get("compensation") or {}).get("compensationTierSummary") or "",
                   posted=j.get("publishedAt"), job_type=re.sub(r"(?<=[a-z])(?=[A-Z])", " ", j.get("employmentType") or ""),
                   category=[j.get("department"), j.get("workplaceType")])

def workable(get, slug, keep=None):
    data = get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true") or {}
    for j in data.get("jobs", []):
        if keep and not keep(j.get("title")): continue
        loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        if j.get("telecommuting"): loc = (loc + ", Remote").strip(", ")
        yield _job(f"wk-{j.get('shortcode')}", j.get("title"), data.get("name") or slug, j.get("url"),
                   "Workable", j.get("description"), loc, posted=j.get("published_on") or j.get("created_at"),
                   job_type=j.get("employment_type"), level=j.get("experience"),
                   category=[j.get("department"), j.get("function")])

def smartrecruiters(get, slug, keep=None):
    for j in (get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100") or {}).get("content", []):
        if keep and not keep(j.get("name")): continue
        l = j.get("location") or {}
        loc = ", ".join(x for x in (l.get("city"), l.get("country")) if x) + (", Remote" if l.get("remote") else "")
        yield _job(f"sr-{j.get('id')}", j.get("name"), (j.get("company") or {}).get("name") or slug,
                   f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", "SmartRecruiters", "", loc.strip(", "),
                   posted=j.get("releasedDate"), job_type=j.get("typeOfEmployment"),
                   level=j.get("experienceLevel"), category=j.get("function"))

def recruitee(get, slug, keep=None):
    for j in (get(f"https://{slug}.recruitee.com/api/offers/") or {}).get("offers", []):
        if keep and not keep(j.get("title")): continue
        pay = j.get("salary") or {}
        yield _job(f"rct-{j.get('id')}", j.get("title"), j.get("company_name") or slug, j.get("careers_url"),
                   "Recruitee", (j.get("description") or "") + (j.get("requirements") or ""), j.get("location") or "",
                   website=f"https://{slug}.recruitee.com",
                   salary=money(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("period")),
                   posted=j.get("published_at") or j.get("created_at"),
                   job_type=(j.get("employment_type_code") or "").replace("_", " "),
                   level=(j.get("experience_code") or "").replace("_", " "), category=j.get("department"))

BOARDS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable,
          "smartrecruiters": smartrecruiters, "recruitee": recruitee}
# The `source` each board's jobs carry. These boards list only open jobs.
BOARD_SOURCES = {"Greenhouse", "Lever", "Ashby", "Workable", "SmartRecruiters", "Recruitee"}

# Companies tracked from the start (each board checked to answer with open jobs, December 2026).
# Settings shows them as lines you can delete; "Add the suggested companies" puts them back.
SUGGESTED_BOARDS = [
    # Indian companies
    "greenhouse:razorpaysoftwareprivatelimited",  # Razorpay
    "greenhouse:groww", "lever:cred", "lever:paytm", "lever:meesho", "smartrecruiters:Swiggy",
    "smartrecruiters:freshworks", "lever:zeta", "lever:mindtickle", "lever:hevodata", "lever:fi", "lever:pocketfm",
    "greenhouse:druva", "greenhouse:hackerrank", "greenhouse:observeai", "greenhouse:zinier", "greenhouse:turing",
    "ashby:sarvam", "ashby:atlan", "ashby:spotdraft", "ashby:smallest", "ashby:composio",
    # Global companies with offices in India, or remote roles open to India
    "greenhouse:okta", "greenhouse:databricks", "greenhouse:zscaler", "greenhouse:mongodb", "greenhouse:rubrik",
    "greenhouse:stripe", "greenhouse:gitlab", "greenhouse:coinbase", "greenhouse:samsara", "greenhouse:twilio",
    "greenhouse:datadog", "greenhouse:newrelic", "greenhouse:sumologic", "ashby:supabase", "ashby:harvey",
    "ashby:posthog", "ashby:replit", "ashby:openai",
]

# How each board's address looks on a company's careers page (links, embeds, redirects).
_BOARD_LINKS = [
    ("greenhouse", r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)"),
    ("greenhouse", r"(?<![\w.-])(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_-]+)"),
    ("lever", r"(?<![\w.-])jobs\.lever\.co/([A-Za-z0-9_.-]+)"),
    ("ashby", r"(?<![\w.-])jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)"),
    ("workable", r"(?<![\w.-])apply\.workable\.com/([A-Za-z0-9_-]+)"),
    ("smartrecruiters", r"(?<![\w.-])(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    ("recruitee", r"(?<![\w.-])([a-z0-9][a-z0-9-]*)\.recruitee\.com"),
]
_NOT_SLUG = {"embed", "api", "v0", "v1", "j", "jobs", "job_board", "widget", "careers", "www", "static", "assets",
             "app", "help", "blog", "favicon.ico", "robots.txt"}

def boards_in(text):
    """Board lines like "lever:cred" for every job board linked from a page (or written in an address)."""
    out = []
    for kind, rx in _BOARD_LINKS:
        for m in re.finditer(rx, text or "", re.I):
            slug = m.group(1).strip(".")
            if slug and slug.lower() not in _NOT_SLUG: out.append(f"{kind}:{slug}")
    return list(dict.fromkeys(out))

# ---------- matching ----------

def recent(posted, max_days):
    """Posts without a date are kept; dated posts older than max_days are not. max_days 0 = keep all."""
    if not max_days or not posted: return True
    try: age = (datetime.now(timezone.utc).date() - datetime.strptime(posted, "%Y-%m-%d").date()).days
    except ValueError: return True
    return age <= max_days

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
        elif want == "india" and _INDIA_PLACES.search(loc):
            return True    # "Gurugram", "Bengaluru, KA": an Indian city or state is India
        elif want in loc:
            return True
    return False
