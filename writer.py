"""Writes outreach emails with Gemini, OpenAI (or any OpenAI-compatible API), or a local Ollama model.

Three kinds of email:
  placement      - "you're hiring for X; we have trained engineers who fit, can I send profiles?"
  collaboration  - "we'd like to set up a hiring/learning partnership with you" (introduces the org)
  partnership    - introduces the organisation, what students learn and why, says where we saw their open
                   role, and asks to collaborate and to consider our students for it (the automatic drafts)

The prompt is built to avoid the things that make cold email read as AI-written or templated:
stock openers, flattery, buzzwords, long paragraphs, bullet lists, em dashes and vague asks.
Output is checked for those and rewritten once if any slip through.
"""
import time, os, re, httpx

MODES = ("placement", "collaboration", "partnership")
# Body length in words. A partnership email introduces the organisation too, so it gets more room.
LENGTH = {"placement": (70, 130), "collaboration": (70, 130), "partnership": (120, 180)}

BANNED = [
    "i hope this email finds you well", "i hope this finds you well", "i hope you're doing well",
    "i hope you are doing well", "i came across", "i stumbled upon", "i wanted to reach out",
    "i am writing to", "i'm writing to", "reaching out to", "excited to", "thrilled", "delve",
    "leverage", "synergy", "synergies", "cutting-edge", "game-changer", "game changer", "innovative",
    "passionate", "dynamic", "furthermore", "moreover", "in today's", "fast-paced", "landscape",
    "i would love to", "i'd love to", "esteemed", "kindly", "please do the needful", "look forward to hearing",
    "best regards,", "warm regards", "touch base", "circle back", "win-win", "value proposition",
    "unlock", "empower", "seamless", "testament", "resonate", "align perfectly", "perfect fit",
]

SYSTEM = """You write short first-contact emails that busy recruiters and founders actually answer.
You sound like a specific, real person typing a quick note between meetings, not a marketing team.

How it must read:
- {length} words in the body. Short paragraphs of 1 to 3 sentences. No bullet points, no bold, no headings.
- Plain words. Contractions are fine. Vary sentence length. One small, honest human touch is fine.
- Open with the reason you're writing to *them* specifically (the role they posted or something concrete
  about the company). Never open with your own name or organisation, and never with pleasantries.
- Mention exactly one concrete detail from the job post or company info, in your own words. Don't quote it.
- Make one small, specific ask that is easy to say yes to (e.g. "Can I send you three profiles?" or
  "Open to a 15-minute call next week?"). Don't ask for several things.
- No flattery, no hype, no exclamation marks, no em dashes, no emojis.
- Never use these words or phrases: {banned}.
- Subject line: 3 to 7 words, lowercase except names, specific to them, no clickbait, no "Re:".
- Use only facts given below about the sender. Do not invent numbers, outcomes, student names,
  companies, partnerships or claims. If a detail is missing, leave it out rather than guess.
- Keep any [bracketed placeholders] exactly as written.
- Sign off with a simple "Thanks," or "Cheers," then the sign-off given in the sender facts.

Return exactly this format and nothing else:
Subject: <subject>

<body>"""

PLACEMENT = """Goal: the company is hiring for the role below. Offer them candidates from our programme for it.
Connect one requirement in the job post to what our students actually do (from the sender facts)."""

COLLAB = """Goal: introduce our organisation and propose a collaboration (for example a hiring partnership,
internships, mentoring or a guest session; pick what fits the sender facts). Their open role is a good
reason to write now, but the email is about working together, not one job."""

PARTNERSHIP = """Goal: a first email to start a hiring partnership. In this order, briefly and in your own words:
1. Why you're writing to them now: you saw their open role (name it) and where you saw it (given below).
   Show you understood the role with one concrete detail from the post.
2. Who the sender's organisation is and its purpose, using only the sender facts.
3. What the students learn and build (skills from the sender facts), linked to what this role needs.
4. The ask: would they be open to a collaboration, and to considering a few of our students for this role
   or similar ones? Offer one easy next step (for example: share 3 profiles, or a 15-minute call).
Keep it warm and specific. It is about working together over time, with this role as the reason to start."""

# A "job" made from your company list (Companies → Write email) has no open role behind it.
COMPANY_SOURCE = "Your company list"

INTRO = """Goal: a first email to a company that has no open role we are answering. Introduce our organisation and
propose working together (a hiring partnership, internships, mentoring or a guest session; pick what fits the
sender facts). Open with one concrete thing about the company from its website (given below), in your own words,
and why that makes our students a good fit for them. Don't mention a job opening and don't suggest they are hiring.
Make one small ask."""

def build_prompt(job, mode, profile, pitch, about="", contact_name="", style_sample="", note=""):
    no_role = job.get("source") == COMPANY_SOURCE
    if no_role: about = about or job.get("description") or ""
    greet = f"Address them by first name: {contact_name.split()[0]}." if contact_name else \
        "You don't know the reader's name: open with 'Hi there,' or 'Hi <Company> team,'."
    parts = [
        INTRO if no_role else {"placement": PLACEMENT, "collaboration": COLLAB, "partnership": PARTNERSHIP}.get(mode, PLACEMENT),
        f"\nSENDER FACTS (the only facts you may use about the sender):\n{profile.strip()}",
        f"\nWHAT WE'RE OFFERING IN THIS EMAIL:\n{pitch.strip()}" if pitch.strip() else "",
        f"\nRECIPIENT: {greet}",
        f"\nCOMPANY: {job.get('company') or 'unknown'}",
        f"About the company (from their website): {about}" if about else "",
        "" if no_role else f"\nROLE: {job.get('title')}" + (f" ({job.get('location')})" if job.get("location") else ""),
        f"Where we saw the role: {job['source']}" + (f" ({job['url']})" if job.get("url") else "")
        if mode == "partnership" and job.get("source") and not no_role else "",
        f"Their website: {job['domain']}" if (mode == "partnership" or no_role) and job.get("domain") else "",
        "" if no_role else f"Job post (excerpt):\n{(job.get('description') or '')[:2500]}",
        f"\nEXTRA NOTE FROM THE SENDER, weave it in naturally: {note}" if note else "",
        f"\nHere is an email the sender wrote themselves. Match its tone, rhythm and sign-off style, "
        f"but not its content:\n---\n{style_sample.strip()}\n---" if style_sample.strip() else "",
    ]
    return "\n".join(p for p in parts if p)

def problems(text, mode="placement"):
    t = text.lower()
    found = [b for b in BANNED if b in t]
    if "—" in text: found.append("em dashes")
    if re.search(r"^\s*[-*•]\s", text, re.M): found.append("bullet points")
    if "!" in text: found.append("exclamation marks")
    body = text.split("\n", 2)[-1]
    most = LENGTH.get(mode, LENGTH["placement"])[1]
    if len(body.split()) > most + 40: found.append(f"too long (keep the body under {most} words)")
    if not text.lstrip().lower().startswith("subject:"): found.append("missing 'Subject:' first line")
    return found

def tidy(text):
    text = text.strip().strip("`").strip()
    text = re.sub(r"^\*\*?subject:?\*\*?:?", "Subject:", text, flags=re.I)
    text = text.replace(" — ", ", ").replace("—", ", ").replace(" – ", ", ")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    lines = text.split("\n")
    if lines and lines[0].lower().startswith("subject:"):
        lines[0] = "Subject: " + lines[0].split(":", 1)[1].strip().strip('"')
        if len(lines) > 1 and lines[1].strip(): lines.insert(1, "")
    return "\n".join(lines).strip()

# ---------- providers ----------

_ollama_seen = {"at": 0.0, "up": False}

def ollama_running():
    """True if a local Ollama server answers. Checked at most once a minute."""
    now = time.time()
    if now - _ollama_seen["at"] > 60:
        try:
            r = httpx.get(os.getenv("OLLAMA_URL", "http://127.0.0.1:11434") + "/api/tags", timeout=1.5)
            _ollama_seen["up"] = r.status_code == 200
        except httpx.HTTPError:
            _ollama_seen["up"] = False
        _ollama_seen["at"] = now
    return _ollama_seen["up"]

def provider():
    """Open source first: a local Ollama model if it's running, then Gemini, then OpenAI."""
    p = os.getenv("AI_PROVIDER", "auto").lower()
    if p != "auto": return p
    if ollama_running(): return "ollama"
    if os.getenv("GEMINI_API_KEY"): return "gemini"
    if os.getenv("OPENAI_API_KEY"): return "openai"
    return "ollama"

def call(system, prompt, client=None):
    p = provider()
    c = client or httpx.Client(timeout=120)
    try:
        if p == "gemini":
            model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
            r = c.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                       headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                       json={"systemInstruction": {"parts": [{"text": system}]},
                             "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                             "generationConfig": {"temperature": 0.9}})
            r.raise_for_status()
            cand = (r.json().get("candidates") or [{}])[0]
            return "".join(part.get("text", "") for part in (cand.get("content") or {}).get("parts", []))
        if p == "openai":
            base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            r = c.post(f"{base}/chat/completions",
                       headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                       json={"model": os.getenv("OPENAI_MODEL", "gpt-5-mini"),
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": prompt}]})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"] or ""
        url = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
        r = c.post(f"{url}/api/generate", timeout=180,
                   json={"model": os.getenv("OLLAMA_MODEL", "llama3.2"), "system": system,
                         "prompt": prompt, "stream": False})
        r.raise_for_status()
        return r.json().get("response", "")
    except KeyError as e:
        raise RuntimeError(f"{p}: missing setting {e}") from e
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"{p} returned {e.response.status_code}: {e.response.text[:300]}") from e
    except httpx.HTTPError as e:
        raise RuntimeError(f"Could not reach {p}: {e}") from e

def write(job, mode, profile, pitch, about="", contact_name="", style_sample="", note="", client=None):
    if mode not in MODES: mode = "placement"
    lo, hi = LENGTH[mode]
    system = SYSTEM.format(banned=", ".join(f'"{b}"' for b in BANNED), length=f"{lo} to {hi}")
    prompt = build_prompt(job, mode, profile, pitch, about, contact_name, style_sample, note)
    text = tidy(call(system, prompt, client))
    issues = problems(text, mode)
    if text and issues:
        retry = (prompt + f"\n\nYour previous draft is below. Rewrite it to fix these problems: "
                 f"{', '.join(issues)}. Keep everything else.\n---\n{text}\n---")
        better = tidy(call(system, retry, client))
        if better and len(problems(better, mode)) < len(issues): text = better
    if not text: raise RuntimeError(f"{provider()} returned an empty draft.")
    return text


# ---------- "About you", written from the organisation's own website ----------

PROFILE_SYSTEM = """You write the SENDER FACTS that an email assistant will use when writing outreach emails for
this person. The assistant may use only these facts, so they must be accurate.

Rules:
- Use only facts found in the website text below and the details the person gave. Never add numbers, dates,
  partner names, outcomes, awards or claims that the text does not state. If something isn't there, leave it out.
- First person, from the sender: start "I'm <name>, <role> at <organisation>."
- 90 to 160 words. Plain sentences in short paragraphs. No bullet points, no markdown, no headings, no em dashes.
- Cover, in this order and only where the text supports it: what the organisation is and its purpose; who the
  students are and how the programme works (for example free, residential, duration); what students learn and
  build, naming the specific skills and tools the site names; anything the site says about hiring partners,
  placements or internships.
- End with one line exactly like: Sign off with: <name>, <role>, <organisation><, phone if given>
- Keep any [bracketed placeholders] in the details exactly as written, e.g. [Your name].

Return only the facts text, nothing else."""

def write_profile(site_text, name, role, org, phone="", extra="", client=None):
    details = [f"Name: {name}", f"Role: {role}", f"Organisation: {org}"]
    if phone: details.append(f"Phone: {phone}")
    if extra: details.append(f"Also true, from the person: {extra}")
    prompt = "DETAILS FROM THE PERSON:\n" + "\n".join(details) + f"\n\nWEBSITE TEXT:\n{site_text}"
    text = tidy(call(PROFILE_SYSTEM, prompt, client))
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    if not text: raise RuntimeError(f"{provider()} returned nothing.")
    return text
