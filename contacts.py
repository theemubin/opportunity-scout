"""Find who to email at a company, for free first.

Order of work (it stops spending effort once it has a good HR/careers address):
  1. Emails written in the job post itself (often the recruiter's own address).
  2. The company's own website: careers, jobs, contact, about and team pages.
     Reads mailto: links, plain addresses, "name [at] company [dot] com" and
     Cloudflare-protected addresses. Honours robots.txt and fetches at most ~12 pages.
  3. Standard role mailboxes (careers@, hr@, jobs@) when the domain accepts mail (MX record).
     These are marked "guess" because nobody can confirm a mailbox exists without sending to it.
  4. Hunter.io, only if nothing good was found and HUNTER_API_KEY is set. Results are cached
     per company by the app, so each company costs at most one Hunter search, ever.
"""
import os, re, html, time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

UA = "OpportunityScout/1.0 (+https://github.com/theemubin/opportunity-scout)"

# Job boards, ATS and social sites: their domain is never the employer's.
NOT_EMPLOYER = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "recruitee.com",
    "himalayas.app", "remotive.com", "remotive.io", "arbeitnow.com", "remoteok.com", "remoteok.io", "jobicy.com",
    "themuse.com", "adzuna.com", "adzuna.in", "linkedin.com", "indeed.com", "glassdoor.com", "naukri.com",
    "wellfound.com", "angel.co", "breezy.hr", "bamboohr.com", "jobvite.com", "myworkdayjobs.com",
    "icims.com", "zohorecruit.com", "zohorecruit.in", "keka.com", "freshteam.com", "darwinbox.in",
    "instahyre.com", "cutshort.io", "hirist.tech", "iimjobs.com", "foundit.in", "internshala.com",
    "google.com", "goo.gl", "bit.ly", "forms.gle", "typeform.com", "notion.site", "github.com",
    "youtube.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "medium.com", "t.co",
    "gmail.com", "outlook.com", "yahoo.com", "hotmail.com", "workatastartup.com", "ycombinator.com",
    "teamtailor.com", "personio.de", "personio.com", "pinpointhq.com", "rippling.com", "gem.com",
)
FREE_MAIL = ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "yahoo.co.in",
             "rediffmail.com", "icloud.com", "proton.me", "protonmail.com")
TWO_PART_SUFFIX = ("co.in", "org.in", "net.in", "firm.in", "gen.in", "ind.in", "ac.in", "co.uk", "org.uk",
                   "com.au", "com.br", "co.jp", "com.sg", "com.my", "co.za", "co.nz", "com.mx", "com.tr")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
URL_RE = re.compile(r"https?://[^\s\"'<>)]+|(?<![@\w.])(?:www\.)?[a-z0-9-]+\.(?:com|io|in|co|ai|org|tech|dev|app|net|co\.in)\b", re.I)
HR_WORDS = re.compile(r"\b(hr|careers?|jobs?|talent|recruit\w*|hiring|people|placements?|campus|ta|humanresources)\b", re.I)
HR_TITLE = re.compile(r"recruit|talent|human resources|\bhr\b|people (ops|operations|partner|team)|hiring|campus", re.I)
GENERIC = re.compile(r"^(info|contact|hello|hi|team|admin|office|enquiry|enquiries|inquiries|support|connect|mail|business|partnerships?)$", re.I)
JUNK_LOCAL = re.compile(r"no-?reply|do-?not-?reply|postmaster|abuse|unsubscribe|bounce|mailer-daemon|example|yourname|name$|email$|user$|privacy|gdpr|dpo|legal|security|press|media|investor", re.I)
JUNK_DOMAIN = re.compile(r"example\.|sentry|wixpress|domain\.com|email\.com|yourcompany|company\.com|godaddy|cloudflare|\.(png|jpe?g|gif|svg|webp|css|js)$", re.I)
PAGE_WORDS = re.compile(r"career|jobs?\b|join|hiring|work-with-us|contact|about|team|people|company|culture|"
                        r"reach|get-in-touch|support|help|privacy|legal|terms|imprint|impressum", re.I)
NOT_CONTACT_PAGE = re.compile(r"/(blog|news|press|insights|articles?|stories|events?|resources|webinars?|podcasts?|case-studies)/", re.I)
STANDARD_PATHS = ("/careers", "/jobs", "/join-us", "/contact", "/contact-us", "/about", "/about-us", "/team", "/company")

# ---------- domains ----------

def registrable(host):
    host = (host or "").lower().split(":")[0].strip(".")
    if host.startswith("www."): host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in TWO_PART_SUFFIX: return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host

def brand(domain):
    """'micro1.io' and 'micro1.ai' are the same company: compare the name part only."""
    d = registrable(domain)
    for suf in TWO_PART_SUFFIX:
        if d.endswith("." + suf): return d[:-len(suf) - 1]
    return d.rsplit(".", 1)[0]

def same_company(a, b):
    return bool(a and b) and (registrable(a) == registrable(b) or brand(a) == brand(b))

def domain_of(url):
    if not url: return ""
    if "://" not in url: url = "https://" + url
    try: return registrable(urlparse(url).hostname or "")
    except ValueError: return ""

def is_employer_domain(d):
    return bool(d) and "." in d and not any(d == x or d.endswith("." + x) for x in NOT_EMPLOYER)

def company_tokens(company):
    words = re.findall(r"[a-z0-9]+", (company or "").lower())
    stop = {"inc", "llc", "ltd", "limited", "pvt", "private", "technologies", "technology", "tech", "labs",
            "solutions", "software", "the", "co", "corp", "corporation", "group", "global", "india", "gmbh", "hq",
            "io", "ai", "com", "app", "dev", "uk", "us", "llp", "plc"}
    return [w for w in words if w not in stop and len(w) > 1] or words

def guess_domains(company):
    toks = company_tokens(company)
    if not toks: return []
    joined, first = "".join(toks), toks[0]
    out = []
    for base in dict.fromkeys([joined, first, "-".join(toks)]):
        for tld in ("com", "io", "in", "co", "ai", "co.in", "tech", "app"):
            out.append(f"{base}.{tld}")
    return out

def find_domain(job, fetch, resolves):
    """Best guess at the employer's own domain, or ''."""
    toks = company_tokens(job.get("company"))
    cands = [job.get("website"), job.get("url")]
    found = URL_RE.findall(job.get("description") or "") + [e.split("@")[1] for e in EMAIL_RE.findall(job.get("description") or "")]
    # Prefer links in the post that look like the company's name.
    found.sort(key=lambda u: not any(t in domain_of(u) for t in toks))
    for u in cands + found:
        d = domain_of(u)
        if is_employer_domain(d) and d not in FREE_MAIL: return d
    # "Contxt.io" is already a domain.
    if re.fullmatch(r"[a-z0-9-]+\.(io|ai|com|in|co|app|dev|tech|co\.in)", (job.get("company") or "").strip().lower()):
        return job["company"].strip().lower()
    for d in guess_domains(job.get("company")):
        if not resolves(d): continue
        page = fetch(f"https://{d}/")
        if page and names_company(page[1], toks):
            final = domain_of(page[0])
            same = brand(d) in brand(final) or brand(final) in brand(d)
            return final if same and is_employer_domain(final) else d
    return ""

def names_company(page_html, toks):
    """Does this page belong to the company? Its name must appear on it (title, text or page data).
    Parked domains and namesakes ("Syd Life AI" vs syd.com) fail this."""
    if not toks: return False
    words = re.findall(r"[a-z0-9]+", html.unescape(page_html).lower())
    text, wordset = " " + " ".join(words) + " ", set(words)
    if len(toks) >= 2 and (f" {toks[0]} {toks[1]} " in text or toks[0] + toks[1] in wordset): return True
    # One distinctive word is enough ("altaqadum", "photon"), a short or common one is not ("syd").
    return (len(toks) == 1 or len(toks[0]) >= 6) and toks[0] in wordset

# ---------- extracting emails from a page ----------

def decode_cf(hexstr):
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""

def deobfuscate(text):
    t = re.sub(r"\s*[\[\(\{<]\s*(at|@)\s*[\]\)\}>]\s*", "@", text, flags=re.I)
    t = re.sub(r"\s*[\[\(\{<]\s*(dot|\.)\s*[\]\)\}>]\s*", ".", t, flags=re.I)
    return re.sub(r"(\w)\s+at\s+(\w[\w-]*)\s+dot\s+(\w{2,})", r"\1@\2.\3", t, flags=re.I)

def visible_text(page_html):
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page_html)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t))).strip()

def emails_in(page_html, domain=""):
    """Return [(email, context)] from raw html, where context is ~120 chars of nearby visible text.
    With `domain`, also picks up the company's own addresses hidden in scripts and page data."""
    found = []
    if domain:
        for m in EMAIL_RE.finditer(html.unescape(page_html)):
            if same_company(m.group(0).split("@")[1], domain): found.append((m.group(0), ""))
    for m in re.finditer(r'data-cfemail="([0-9a-fA-F]+)"|email-protection#([0-9a-fA-F]+)', page_html):
        e = decode_cf(m.group(1) or m.group(2))
        if EMAIL_RE.fullmatch(e or ""): found.append((e, ""))
    for m in re.finditer(r'mailto:([^"\'?>\s]+)', page_html, re.I):
        found.append((html.unescape(m.group(1)).replace("%40", "@"), ""))
    text = deobfuscate(visible_text(page_html))
    for m in EMAIL_RE.finditer(text):
        found.append((m.group(0), text[max(0, m.start() - 120): m.end() + 40]))
    return found

def usable(email):
    email = email.strip().strip(".").lower()
    if not EMAIL_RE.fullmatch(email): return ""
    local, dom = email.split("@", 1)
    if JUNK_LOCAL.search(local) or JUNK_DOMAIN.search(dom) or len(local) > 40: return ""
    return email

def name_from(local):
    parts = re.split(r"[._-]", local)
    if len(parts) == 2 and all(p.isalpha() and len(p) > 1 for p in parts):
        return " ".join(p.capitalize() for p in parts)
    return ""

def score(email, domain, where, context):
    local, dom = email.split("@", 1)
    on_domain = domain and (dom == domain or dom.endswith("." + domain) or same_company(dom, domain))
    s, kind = 10, "other"
    if where == "job post":                      s, kind = 95, "from job post"
    elif HR_WORDS.search(local.replace(".", " ").replace("_", " ")): s, kind = 90, "hr mailbox"
    elif HR_TITLE.search(context or ""):         s, kind = 88, "hr person"
    elif GENERIC.match(local):                   s, kind = 45, "general inbox"
    elif name_from(local):                       s, kind = 55, "person"
    if on_domain: s += 5
    elif where != "job post": s -= 30
    if re.search(r"career|job|join|hiring", where or "", re.I): s += 3
    return max(s, 1), kind

# ---------- crawling ----------

class Site:
    def __init__(self, client, domain, max_pages=12, delay=0.4):
        self.c, self.domain, self.max, self.delay = client, domain, max_pages, delay
        self.robots, self.fetched = None, 0
        self.host = domain  # exact host the home page ended up on, e.g. www.acme.io

    def allowed(self, url):
        if self.robots is None:
            self.robots = RobotFileParser()
            try:
                r = self.c.get(f"https://{self.host}/robots.txt", timeout=8)
                self.robots.parse(r.text.splitlines() if r.status_code == 200 else [])
            except Exception:
                self.robots.parse([])
        return self.robots.can_fetch(UA, url)

    def get(self, url):
        """(final_url, html) or None."""
        if self.fetched >= self.max or not self.allowed(url): return None
        self.fetched += 1
        if self.fetched > 1 and self.delay: time.sleep(self.delay)
        try:
            r = self.c.get(url, timeout=12, follow_redirects=True, headers={"User-Agent": UA})
        except Exception:
            return None
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"): return None
        if domain_of(str(r.url)) != self.domain:
            # The home page may move to the company's real domain (micro1.io -> micro1.ai). Follow it once.
            moved = domain_of(str(r.url))
            b0, b1 = brand(self.domain), brand(moved)
            # highlevel.com -> gohighlevel.com yes; mozilla.com -> firefox.com, handshake.co -> shopify.com no.
            if not (self.fetched == 1 and is_employer_domain(moved) and (b0 in b1 or b1 in b0)): return None
            self.domain, self.robots = moved, None
        if self.fetched == 1: self.host = urlparse(str(r.url)).hostname or self.host
        return str(r.url), r.text[:1_500_000]

    def sitemap_pages(self):
        """Contact, careers, about and policy pages listed in /sitemap.xml (one level of sitemap index)."""
        urls, todo = [], [f"https://{self.host}/sitemap.xml"]
        for _ in range(3):
            if not todo or not self.allowed(todo[0]): break
            try:
                r = self.c.get(todo.pop(0), timeout=10, follow_redirects=True, headers={"User-Agent": UA})
            except Exception:
                break
            if r.status_code != 200: break
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text[:2_000_000])
            if "<sitemapindex" in r.text[:2000]:
                todo = sorted(locs, key=lambda u: 0 if re.search(r"page|main|static", u, re.I) else 1)[:2]
                continue
            urls += [u for u in locs if domain_of(u) == self.domain and
                     re.search(r"contact|career|jobs?\b|join|about|team|reach|support|privacy|legal|imprint", u, re.I)
                     and not NOT_CONTACT_PAGE.search(u) and not re.search(r"/careers?/[^/]+/[^/]+", u, re.I)]
            break
        return urls[:15]

def links(base_url, page_html, domain):
    out = []
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page_html, re.I | re.S):
        href, label = m.group(1), re.sub(r"<[^>]+>", " ", m.group(2))
        url = urljoin(base_url, href)
        if (url.startswith("http") and domain_of(url) == domain and PAGE_WORDS.search(href + " " + label)
                and not NOT_CONTACT_PAGE.search(url)):
            out.append(url.split("?")[0])
    return list(dict.fromkeys(out))

def about_text(page_html):
    bits = []
    for pat in (r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name|property)=["\'](?:og:)?description',
                r"<title[^>]*>(.*?)</title>"):
        m = re.search(pat, page_html, re.I | re.S)
        if m: bits.append(html.unescape(m.group(1)).strip())
    return " | ".join(dict.fromkeys(b for b in bits if b))[:500]

def page_rank(url):
    if re.search(r"career|job|join|hiring", url, re.I): return 0
    if re.search(r"contact|reach|get-in-touch", url, re.I): return 1
    if re.search(r"about|team|people|company", url, re.I): return 2
    if re.search(r"support|help", url, re.I): return 3
    return 4  # privacy, legal, terms: often list an official contact address

def crawl(client, domain, max_pages=15, delay=0.4):
    """Returns (emails_by_address, about, domain). The domain changes if the home page moved to another one.
    emails_by_address = {email: {"where":url,"context":str}}."""
    site, found, about = Site(client, domain, max_pages, delay), {}, ""
    home = site.get(f"https://{domain}/")
    domain = site.domain
    queue = []
    if home:
        about = about_text(home[1])
        for e, ctx in emails_in(home[1], domain): found.setdefault(e, {"where": home[0], "context": ctx})
        queue = links(home[0], home[1], domain)
    queue += site.sitemap_pages()
    queue += [f"https://{site.host}{p}" for p in STANDARD_PATHS]
    queue = sorted(dict.fromkeys(u.rstrip("/") for u in queue), key=page_rank)
    seen = {f"https://{site.host}", home[0].rstrip("/") if home else ""}
    for url in queue:
        if url in seen: continue
        seen.add(url)
        page = site.get(url)
        if not page: continue
        seen.add(page[0].rstrip("/"))
        for e, ctx in emails_in(page[1], domain): found.setdefault(e, {"where": page[0], "context": ctx})
        if re.search(r"about", url) and page and not about:
            about = visible_text(page[1])[:500]
    return found, about, domain

# ---------- role mailbox guesses ----------

def has_mx(domain):
    try:
        import dns.resolver
        return bool(dns.resolver.resolve(domain, "MX", lifetime=5))
    except Exception:
        return False

def resolves(domain):
    import socket
    try: socket.getaddrinfo(domain, 443); return True
    except OSError: return False

# ---------- Hunter (paid fallback) ----------

def hunter(client, domain, key):
    try:
        r = client.get("https://api.hunter.io/v2/domain-search",
                       params={"domain": domain, "api_key": key, "limit": 10}, timeout=20)
        data = r.json()
    except Exception as e:
        return [], f"Hunter lookup failed: {e}"
    if r.status_code != 200:
        msg = ((data.get("errors") or [{}])[0]).get("details") or f"HTTP {r.status_code}"
        return [], f"Hunter: {msg}"
    out = []
    for e in (data.get("data") or {}).get("emails", []):
        name = " ".join(x for x in (e.get("first_name"), e.get("last_name")) if x)
        title = " ".join(x for x in (e.get("position"), e.get("department")) if x)
        out.append({"email": e.get("value", "").lower(), "name": name, "title": title,
                    "context": title, "where": "hunter.io"})
    return out, ""

# ---------- main entry ----------

def detect_domain(client, job, resolve=None):
    resolve = resolve or resolves
    def fetch(url):
        try:
            r = client.get(url, timeout=10, follow_redirects=True, headers={"User-Agent": UA})
            return (str(r.url), r.text) if r.status_code == 200 else None
        except Exception:
            return None
    return find_domain(job, fetch, resolve)

def find_contacts(client, job, cached=None, mx=has_mx, resolve=resolves, hunter_key=None, delay=0.4):
    """Returns {"domain", "about", "contacts":[{email,name,kind,score,where}], "hunter_used", "note"}.
    `cached` is a previous result for this company domain; if present the website is not crawled again."""
    hunter_key = hunter_key if hunter_key is not None else os.getenv("HUNTER_API_KEY", "")

    domain = (cached or {}).get("domain") or job.get("domain") or detect_domain(client, job, resolve)
    raw = {}  # email -> info
    for e in EMAIL_RE.findall(deobfuscate(job.get("description") or "")):
        raw.setdefault(e, {"where": "job post", "context": ""})

    if cached:
        about, hunter_used = cached.get("about", ""), cached.get("hunter_used", False)
        for c in cached.get("contacts", []):
            if c.get("where") != "job post": raw.setdefault(c["email"], c)
    else:
        about, hunter_used = "", False
        if domain:
            site_emails, about, domain = crawl(client, domain, delay=delay)
            for e, info in site_emails.items(): raw.setdefault(e, info)

    contacts = {}
    for e, info in raw.items():
        e2 = usable(e)
        if not e2 or e2 in contacts: continue
        if info.get("kind") == "guess":
            contacts[e2] = dict(info); continue
        s, kind = score(e2, domain, info.get("where", ""), info.get("context", "") + " " + info.get("title", ""))
        guessed_name = name_from(e2.split("@")[0]) if kind in ("person", "hr person", "from job post") else ""
        if HR_WORDS.search(e2.split("@")[0].replace(".", " ")): guessed_name = ""
        contacts[e2] = {"email": e2, "name": info.get("name") or guessed_name,
                        "title": info.get("title", ""), "kind": kind, "score": s, "where": info.get("where", "")}

    note = ""
    good = any(c["score"] >= 80 for c in contacts.values())
    # Guesses always rank below any address the company actually published.
    if domain and not good and not cached and mx(domain):
        for i, local in enumerate(("careers", "hr", "jobs")):
            e = f"{local}@{domain}"
            contacts.setdefault(e, {"email": e, "name": "", "title": "", "kind": "guess", "score": 30 - i,
                                    "where": "standard mailbox (domain accepts email; not confirmed)"})
    if domain and not good and hunter_key and not hunter_used:
        found, note = hunter(client, domain, hunter_key)
        hunter_used = True
        for h in found:
            e2 = usable(h["email"])
            if not e2: continue
            s, kind = score(e2, domain, "hunter.io", h["context"])
            contacts[e2] = {"email": e2, "name": h["name"], "title": h["title"], "kind": kind,
                            "score": s, "where": "hunter.io"}
    if not domain:
        note = note or "Couldn't work out the company's website. Add it on the card and look again."

    ranked = sorted(contacts.values(), key=lambda c: -c["score"])
    return {"domain": domain, "about": about, "contacts": ranked, "hunter_used": hunter_used, "note": note}
