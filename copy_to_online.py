"""Copies your jobs, company contacts and settings from this computer (scout.db, config.json) into the
online database, so the hosted app starts with everything you already have.

    DATABASE_URL='postgresql://...' python copy_to_online.py

Safe to run twice: rows already online are left as they are. Keys and the Gmail sign-in are not copied;
add those online (Render settings and the Connect Gmail button)."""
import json, os, sqlite3, sys
from pathlib import Path

HERE = Path(__file__).parent
url = os.getenv("DATABASE_URL", "").strip()
if not url.startswith(("postgres://", "postgresql://")):
    sys.exit("Set DATABASE_URL to your Neon connection string first (it starts with postgresql://).")
local = HERE / "scout.db"
if not local.exists():
    sys.exit("No scout.db here, so there's nothing to copy.")

import app   # with DATABASE_URL set, importing the app creates the online tables

src = sqlite3.connect(local)
src.row_factory = sqlite3.Row
copied = {}
with app.db() as dst:
    for table, key in (("jobs", "id"), ("companies", "domain")):
        online_cols = {d.name for d in dst.execute(f"select * from {table} limit 0").description}
        n = 0
        for r in src.execute(f"select * from {table}"):
            r = {k: r[k] for k in r.keys() if k in online_cols}
            cols = ",".join(r)
            marks = ",".join("?" for _ in r)
            cur = dst.execute(f"insert into {table}({cols}) values({marks}) on conflict({key}) do nothing",
                              list(r.values()))
            n += cur.rowcount
        copied[table] = n
    # Settings are saved in scout.db now; older copies of the app kept them in config.json.
    has_table = src.execute("select 1 from sqlite_master where name='settings'").fetchone()
    saved = src.execute("select value from settings where key='config'").fetchone() if has_table else None
    cfg_file = HERE / "config.json"
    config = saved["value"] if saved else (cfg_file.read_text() if cfg_file.exists() else None)
    if config:
        dst.execute("insert into settings(key,value) values(?,?) on conflict(key) do nothing",
                    ("config", json.dumps(json.loads(config))))
        copied["settings"] = 1

print(f"Copied {copied.get('jobs', 0)} jobs and {copied.get('companies', 0)} companies"
      + (" and your settings" if copied.get("settings") else "") + " to the online database.")
