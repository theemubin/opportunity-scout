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
    if j.get("region") == sources.OPEN_TO_INDIA: place = f"{_esc(j.get('location') or 'Remote')}, open to India"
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
    if j.get("drafted"): lines.append(f"✍️ Draft saved in your Gmail, to {_esc(j.get('contact'))}")
    emails = [c for c in (j.get("contacts") or []) if c.get("email")][:3]
    if emails:
        lines.append("✉️ " + ", ".join(f"{c['email']} ({KIND.get(c.get('kind'), c.get('kind') or '')})" for c in emails))
    else:
        lines.append("✉️ No email found yet")
    return "\n".join(lines)[:2900]   # Slack's limit for one block is 3000 characters

GMAIL_DRAFTS = "https://mail.google.com/mail/u/0/#drafts"
NEW_TAG = '<b style="color:#b26b00">NEW</b> · '

def drafts_lines(pending):
    """One line per email waiting in Gmail drafts, for Slack and the plain-text email."""
    return [f"{'NEW · ' if d.get('new') else ''}{d['title']} at {d['company']} → {d.get('contact') or '?'}"
            f" (drafted {(d.get('gmail_draft') or '')[:10]})" for d in pending]

def message(picked, added, total_new, app_url="", pending=()):
    if pending:
        text = (f"*✍️ {len(pending)} email{'s' if len(pending) != 1 else ''} waiting in your <{GMAIL_DRAFTS}|Gmail drafts>* "
                "(review and send; then mark the job Emailed)\n" + "\n".join("• " + _esc(x) for x in drafts_lines(pending)[:20]))
        extra = [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}]
    else:
        extra = []
    if not picked:
        text = f"Opportunity Scout: no new India / fresher jobs this run ({added} new jobs in total)."
        return {"text": text, "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}] + extra}
    title = f"{len(picked)} new India / fresher job{'s' if len(picked) != 1 else ''}"
    sub = f"{added} new jobs found this run; {total_new} fit India and freshers"
    if total_new > len(picked): sub += f", showing the best {len(picked)} (the rest come next time)"
    if app_url: sub += f" · <{app_url}|Open Opportunity Scout>"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": sub}]}]
    for j in picked:
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": job_text(j)}}]
    return {"text": title, "blocks": (blocks[:48 - len(extra)] + extra)}

def post_with_token(token, channel, payload, client=None):
    """Posts with a Slack app token (xoxb-… for a bot, xoxp-… for a person) to a channel name or ID."""
    c = client or httpx.Client(timeout=20)
    try:
        r = c.post("https://slack.com/api/chat.postMessage", headers={"Authorization": f"Bearer {token}"},
                   json={"channel": channel, **payload})
        data = r.json()
    finally:
        if client is None: c.close()
    if not data.get("ok"):
        raise RuntimeError(f"Slack said: {data.get('error', r.status_code)}" + HINTS.get(data.get("error"), ""))

def check_token(token, client=None):
    """Who the token belongs to, or why it doesn't work: {"ok", "team", "user", "error"}."""
    c = client or httpx.Client(timeout=20)
    try:
        data = c.post("https://slack.com/api/auth.test", headers={"Authorization": f"Bearer {token}"}).json()
    except Exception as e:
        return {"ok": False, "error": f"Couldn't reach Slack: {type(e).__name__}"}
    finally:
        if client is None: c.close()
    if not data.get("ok"):
        return {"ok": False, "error": f"{data.get('error')}" + HINTS.get(data.get("error"), "")}
    return {"ok": True, "team": data.get("team"), "user": data.get("user"), "bot": bool(data.get("bot_id"))}

HINTS = {
    "invalid_auth": " (the token is wrong or was revoked)",
    "token_expired": " (this token expires; tokens starting xoxe. last about 12 hours. Use a bot token, xoxb-…)",
    "not_authed": " (no token was sent)",
    "channel_not_found": " (check the channel name, or use its ID; for a private channel, invite the app first)",
    "not_in_channel": " (invite the app to the channel: type /invite @YourApp in it)",
    "missing_scope": " (the app needs the chat:write permission)",
    "account_inactive": " (the token's user or app was removed)",
}

def post(webhook, payload, client=None):
    c = client or httpx.Client(timeout=20)
    try:
        r = c.post(webhook, json=payload)
    finally:
        if client is None: c.close()
    if r.status_code != 200:
        raise RuntimeError(f"Slack said {r.status_code}: {r.text[:200]}")

# ---------- email ----------

def _h(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

def _safe(url):
    return url if re.match(r"https?://", url or "") else ""

def subject(picked, when="", drafted=0):
    n = len(picked)
    out = f"{n} new India / fresher job{'s' if n != 1 else ''}" if n else ""
    if drafted: out += (", " if out else "") + f"{drafted} draft{'s' if drafted != 1 else ''} ready in Gmail"
    return (out or "Opportunity Scout") + (f" · {when}" if when else "")

def email_html(picked, added, total_new, app_url="", pending=()):
    """The digest as an email. Plain tables and inline styles, so it reads the same in Gmail and on phones."""
    head = (f"{added} new jobs found; {total_new} fit India and freshers"
            + (f", here are the best {len(picked)} (the rest come next time)" if total_new > len(picked) else ""))
    cards = []
    for j in picked:
        url = _safe(j.get("url"))
        title = f'<a href="{_h(url)}" style="color:#1f6b55;text-decoration:none">{_h(j["title"])}</a>' if url else _h(j["title"])
        place = j.get("city") or j.get("location") or j.get("region") or ""
        if j.get("region") == sources.OPEN_TO_INDIA: place = f"{j.get('location') or 'Remote'}, open to India"
        facts = [place, j.get("experience") or "Experience not said", j.get("salary"), j.get("posted") and f"Posted {j['posted']}"]
        rows = [f'<div style="font-size:17px;font-weight:600">{title}</div>',
                f'<div style="font-size:15px;margin-top:2px">{_h(j.get("company"))}</div>',
                f'<div style="color:#555;font-size:13px;margin-top:4px">{" · ".join(_h(f) for f in facts if f)}</div>']
        snap, sk = snapshot(j.get("description")), skills(f"{j.get('title')} {j.get('description')}")
        if snap: rows.append(f'<div style="margin-top:8px;font-size:14px;color:#222">{_h(snap)}</div>')
        if sk: rows.append(f'<div style="margin-top:4px;font-size:13px;color:#555">Skills: {_h(", ".join(sk))}</div>')
        links = []
        if j.get("domain"): links.append(f'<a href="https://{_h(j["domain"])}" style="color:#1f6b55">{_h(j["domain"])}</a>')
        if url: links.append(f'<a href="{_h(url)}" style="color:#1f6b55">Full job description</a>')
        if links: rows.append(f'<div style="margin-top:6px;font-size:13px">{" · ".join(links)}</div>')
        if j.get("drafted"):
            rows.append(f'<div style="margin-top:6px;font-size:13px;background:#fff4d6;padding:6px 8px;border-radius:6px">'
                        f'✍️ Draft saved in your <a href="{GMAIL_DRAFTS}" style="color:#1f6b55">Gmail drafts</a>, '
                        f'to {_h(j.get("contact"))}. Read it, then send.</div>')
        emails = [c for c in (j.get("contacts") or []) if c.get("email")][:3]
        rows.append('<div style="margin-top:6px;font-size:13px">Email: ' + (", ".join(
            f'<a href="mailto:{_h(c["email"])}" style="color:#1f6b55">{_h(c["email"])}</a> '
            f'<span style="color:#777">({_h(KIND.get(c.get("kind"), c.get("kind") or ""))})</span>' for c in emails)
            or '<span style="color:#777">none found yet</span>') + "</div>")
        book = j.get("company_book") or {}
        if book.get("emails_sent"):
            last = book.get("last") or {}
            rows.append(f'<div style="margin-top:6px;font-size:13px;background:#e8f3ef;padding:6px 8px;border-radius:6px">'
                        f'Contacted before: {book["emails_sent"]} email(s), last {_h((last.get("sent") or "")[:10])} to '
                        f'{_h(last.get("email"))} about {_h(last.get("job_title"))} · {_h(book.get("status"))}</div>')
        cards.append('<tr><td style="padding:14px 0;border-top:1px solid #e3e3e3">' + "".join(rows) + "</td></tr>")
    drafts_html = ""
    if pending:
        items = "".join(
            f'<tr><td style="padding:6px 0;border-top:1px solid #eee;font-size:14px">'
            f'{NEW_TAG if d.get("new") else ""}'
            f'<b>{_h(d["title"])}</b> at {_h(d["company"])}<br>'
            f'<span style="color:#555;font-size:13px">to {_h(d.get("contact"))} · drafted {_h((d.get("gmail_draft") or "")[:10])}</span>'
            f'</td></tr>' for d in pending[:30])
        drafts_html = (f'<h3 style="margin:22px 0 4px;font-size:17px">✍️ Drafts waiting in your Gmail ({len(pending)})</h3>'
                       f'<p style="margin:0 0 6px;color:#555;font-size:13px">Written for you, not sent. Open '
                       f'<a href="{GMAIL_DRAFTS}" style="color:#1f6b55">Gmail drafts</a>, read each one, and send. '
                       f'Then mark the job Emailed in the app.</p>'
                       f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{items}</table>')
    foot = f'<p style="font-size:13px;color:#777">Open <a href="{_h(app_url)}" style="color:#1f6b55">Opportunity Scout</a> to write to them.</p>' if app_url else ""
    return (f'<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:640px;margin:auto;color:#111">'
            f'<h2 style="margin:0 0 4px;font-size:20px">{_h(subject(picked, drafted=sum(1 for d in pending if d.get("new"))))}</h2>'
            + (f'<p style="margin:0 0 8px;color:#555;font-size:14px">{_h(head)}</p>'
               f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{"".join(cards)}</table>' if picked else "")
            + f'{drafts_html}{foot}</div>')

def email_text(picked, added, total_new, app_url="", pending=()):
    out = [subject(picked, drafted=sum(1 for d in pending if d.get("new"))),
           f"{added} new jobs found; {total_new} fit India and freshers.", ""]
    for j in picked:
        emails = ", ".join([c["email"] for c in (j.get("contacts") or []) if c.get("email")][:3])
        out += [f"{j['title']} at {j['company']}",
                " · ".join(x for x in (j.get("city") or j.get("location"), j.get("experience"), j.get("salary")) if x),
                snapshot(j.get("description")), f"Job: {j.get('url') or '-'}",
                f"Website: https://{j['domain']}" if j.get("domain") else "", f"Email: {emails or 'none found yet'}", ""]
    if pending:
        out += [f"DRAFTS WAITING IN YOUR GMAIL ({len(pending)}): review and send, then mark the job Emailed.",
                GMAIL_DRAFTS] + drafts_lines(pending)[:30] + [""]
    if app_url: out.append(f"Open Opportunity Scout: {app_url}")
    return "\n".join(x for x in out if x is not None)
