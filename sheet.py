"""Copies opportunities into a Google Sheet tab, one row per job, in the outreach tracker's own columns.
Rows are only added, never changed: Status, Next Step and the rest are yours to edit in the sheet."""
import json, re

COLUMNS = ["Company", "Role", "Phone", "Email", "Status", "Next Step", "Schedule", "Address",
           "Location", "Experience", "Job link", "Source", "Found on"]
LINK = COLUMNS.index("Job link")
STATUS = {"Found": "New", "Shortlisted": "Shortlisted", "Emailed": "Emailed", "Replied": "Replied",
          "Interview": "Interview", "Closed": "Closed"}

def sheet_id(url):
    """The spreadsheet's id from its address (or the id itself)."""
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else (url or "").strip() if re.fullmatch(r"[A-Za-z0-9_-]{20,}", (url or "").strip()) else ""

def col(n):
    """0 -> A, 12 -> M."""
    return chr(ord("A") + n)

def best_email(j):
    """The address to show: the job's chosen contact, then the best one found. Never a guess (careers@ and
    such, not published by the company) and never one that bounced."""
    try: found = json.loads(j.get("contacts") or "[]")
    except ValueError: found = []
    guessed = {c.get("email") for c in found if c.get("kind") == "guess" or c.get("bounced")}
    if j.get("contact") and j["contact"] not in guessed: return j["contact"]
    for c in found:
        if c.get("email") and c["email"] not in guessed: return c["email"]
    return ""

def row(j):
    exp = j.get("experience") or ("Fresher" if j.get("exp_min") == "0" else "")
    return [j.get("company") or "", j.get("title") or "", "", best_email(j), STATUS.get(j.get("stage"), "New"),
            "", "", "", j.get("city") or j.get("location") or "", exp, j.get("url") or "",
            j.get("source") or "", str(j.get("created") or "")[:10]]

def tab_range(tab, cells):
    return "'" + tab.replace("'", "''") + "'!" + cells
