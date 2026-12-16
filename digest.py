"""The Slack digest: after each scheduled search, posts the new jobs that are in (or open to) India and
fit freshers, each with a short snapshot, the job link, the company website and who to email.

Needs SLACK_WEBHOOK_URL, a Slack "Incoming Webhook" address (see the README, "Daily Slack digest").
"""
import re
import httpx
import sources

SKILLS = ["React", "Next.js", "Angular", "Vue", "JavaScript", "TypeScript", "Node", "Express", "Python", "Django",
          "Flask", "FastAPI", "Java", "Spring", "Kotlin", "Go", "Golang", "Rust", "C++", "C#", ".NET", "PHP",
          "Laravel", "Ruby", "Rails", "SQL", "PostgreSQL", "MySQL", "MongoDB", "Redis", "GraphQL", "REST",
          "AWS", "GCP", "Azure", "Docker", "Kubernetes", "Git", "HTML", "CSS", "Tailwind", "Flutter",
          "React Native", "Android", "iOS", "Swift", "Figma", "Excel", "Power BI", "Tableau", "Machine Learning",
          "LLM", "AI", "Data Analysis", "Selenium", "Testing", "Linux"]
_SKILL_RX = [(s, re.compile(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", re.I if len(s) > 3 else 0))
             for s in SKILLS]

def skills(text, most=6):
    found = [s for s, rx in _SKILL_RX if rx.search(text or "")]
    # "React Native" also matches "React"; keep the longer name only.
    return [s for s in found if not any(s != o and s in o for o in found)][:most]

def snapshot(description, limit=260):
    """The first sentence or two of the job post, in plain text."""
    text = re.sub(r"\s+", " ", description or "").strip()
    if not text: return ""
    out = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(sentence) > limit: break
        out = (out + " " + sentence).strip()
    return out or text[:limit].rsplit(" ", 1)[0] + "…"

def in_cities(j, cities):
    """With a city list, an office job in India must be in one of them. Remote jobs open to India still count:
    you can work them from any city."""
    if not cities or j.get("region") != sources.INDIA: return True
    want = {sources.india_city(c) or c.strip().title() for c in cities}
    return any(c in want for c in (j.get("city") or "").split(", ") if c)

def fits(j, max_experience, cities=()):
    """In India or open to India (and in `cities`, if given), and asks for at most `max_experience` years
    (or doesn't say)."""
    if j.get("region") not in sources.INDIA_FIT or not in_cities(j, cities): return False
    e = j.get("exp_min") or ""
    return e == "" or int(e) <= max_experience

def pick(jobs, max_experience=1, size=15):
    """India before remote, stated-fresher before not-said, then newest first."""
    newest = sorted((j for j in jobs if fits(j, max_experience)), key=lambda j: j.get("posted") or "", reverse=True)
    return sorted(newest, key=lambda j: (j.get("region") != sources.INDIA, (j.get("exp_min") or "") != "0"))[:size]

KIND = {"from job post": "in the job post", "hr mailbox": "HR inbox on their site", "hr person": "HR person",
        "person": "person at company", "general inbox": "general inbox", "guess": "guess, not confirmed",
        "other": "found online", "added by you": "added by you"}

def _esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def job_text(j):
    head = f"*<{j['url']}|{_esc(j['title'])}>* at *{_esc(j['company'])}*" if j.get("url") else \
        f"*{_esc(j['title'])}* at *{_esc(j['company'])}*"
    place = f"*{_esc(j['city'])}*" if j.get("city") else _esc(j.get("location") or j.get("region"))
    if j.get("region") == sources.OPEN_TO_INDIA: place = f"Remote, open to India ({_esc(j.get('location') or 'anywhere')})"
    facts = [f"📍 {place}",
             f"🎓 {_esc(j.get('experience') or 'Experience not said')}"]
    if j.get("salary"): facts.append(f"💰 {_esc(j['salary'])}")
    if j.get("posted"): facts.append(f"🗓 {j['posted']}")
    lines = [head, " · ".join(facts)]
    snap = snapshot(j.get("description"))
    sk = skills(f"{j.get('title')} {j.get('description')}")
    if snap: lines.append(f"> {_esc(snap)}")
    if sk: lines.append("Skills: " + ", ".join(sk))
    links = []
    if j.get("domain"): links.append(f"<https://{j['domain']}|{j['domain']}>")
    if j.get("url"): links.append(f"<{j['url']}|Full job description>")
    if links: lines.append("🔗 " + " · ".join(links))
    book = j.get("company_book") or {}
    if book.get("emails_sent"):
        last = book.get("last") or {}
        lines.append(f"🤝 Contacted before: {book['emails_sent']} email(s), last {last.get('sent', '')[:10]} "
                     f"to {_esc(last.get('email'))} about {_esc(last.get('job_title'))} · status: {_esc(book.get('status'))}")
    elif book.get("status") in ("Partner", "Not interested"):
        lines.append(f"🤝 Company status: {_esc(book['status'])}")
    emails = [c for c in (j.get("contacts") or []) if c.get("email")][:3]
    if emails:
        lines.append("✉️ " + ", ".join(f"{c['email']} ({KIND.get(c.get('kind'), c.get('kind') or '')})" for c in emails))
    else:
        lines.append("✉️ No email found yet")
    return "\n".join(lines)[:2900]   # Slack's limit for one block is 3000 characters

def message(picked, added, total_new, app_url=""):
    if not picked:
        text = f"Opportunity Scout: no new India / fresher jobs this run ({added} new jobs in total)."
        return {"text": text, "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]}
    title = f"{len(picked)} new India / fresher job{'s' if len(picked) != 1 else ''}"
    sub = f"{added} new jobs found this run; {total_new} fit India and freshers"
    if total_new > len(picked): sub += f", showing the best {len(picked)} (the rest come next time)"
    if app_url: sub += f" · <{app_url}|Open Opportunity Scout>"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": sub}]}]
    for j in picked:
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": job_text(j)}}]
    return {"text": title, "blocks": blocks[:50]}

def post(webhook, payload, client=None):
    c = client or httpx.Client(timeout=20)
    try:
        r = c.post(webhook, json=payload)
    finally:
        if client is None: c.close()
    if r.status_code != 200:
        raise RuntimeError(f"Slack said {r.status_code}: {r.text[:200]}")
