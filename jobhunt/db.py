"""SQLite storage for jobs, companies, applications and suppressions."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("JOBHUNT_DB", os.path.join(BASE_DIR, "data", "jobs.db"))

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL,
    source_job_id  TEXT NOT NULL,
    title          TEXT NOT NULL,
    company        TEXT NOT NULL,
    company_key    TEXT,
    hr_emails      TEXT,
    apply_url      TEXT,
    location       TEXT,
    jd_text        TEXT,
    posted_at      TEXT,
    closes_at      TEXT,
    is_walk_in     INTEGER DEFAULT 0,
    walk_in_window TEXT,
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    score          REAL,
    match_reason   TEXT,
    status         TEXT NOT NULL DEFAULT 'new',
    UNIQUE (source, source_job_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_score  ON jobs (score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);

-- One row per company, so we never spam the same HR twice.
CREATE TABLE IF NOT EXISTS companies (
    id              INTEGER PRIMARY KEY,
    company_key     TEXT UNIQUE NOT NULL,
    display_name    TEXT,
    domain          TEXT,
    contact_count   INTEGER DEFAULT 0,
    last_contacted  TEXT
);

-- Every email we compose or send lives here. Nothing is sent twice.
CREATE TABLE IF NOT EXISTS applications (
    id               INTEGER PRIMARY KEY,
    job_id           INTEGER REFERENCES jobs (id),
    template         TEXT,
    resume_variant   TEXT,
    to_addr          TEXT,
    subject          TEXT,
    body             TEXT,
    message_id       TEXT,
    status           TEXT NOT NULL DEFAULT 'draft',
    -- draft | approved | sent | replied | bounced | skipped
    created_at       TEXT NOT NULL,
    sent_at          TEXT,
    followup_sent_at TEXT,
    -- silent | auto-ack | replied | bounced, filled in by `replies`
    reply_status     TEXT,
    reply_evidence   TEXT,
    reply_checked_at TEXT,
    notes            TEXT
);

CREATE INDEX IF NOT EXISTS idx_app_status ON applications (status);

CREATE TABLE IF NOT EXISTS suppressions (
    email      TEXT PRIMARY KEY,
    reason     TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _migrate(con)
    return con


# Columns added after the first release. CREATE TABLE IF NOT EXISTS does not
# touch an existing table, so new columns have to be added explicitly.
_MIGRATIONS = (
    ("applications", "reply_status", "TEXT"),
    ("applications", "reply_evidence", "TEXT"),
    ("applications", "reply_checked_at", "TEXT"),
    ("applications", "intent", "TEXT DEFAULT 'application'"),
)


def _migrate(con: sqlite3.Connection) -> None:
    for table, column, decl in _MIGRATIONS:
        existing = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    con.commit()


def company_key(name: str) -> str:
    """Normalise a company name so 'Simelabs - An Astek Company' and
    'Simelabs' collapse to the same key."""
    import re

    key = name.lower()
    key = re.split(r"\s[-–—]\s|\s*\(|,", key)[0]
    key = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|corp|company|co)\b\.?", "", key)
    key = re.sub(r"[^a-z0-9]+", "", key)
    return key or name.lower()


def contacted_within(con: sqlite3.Connection, days: int = 60) -> set[str]:
    """Company keys contacted in the last `days`, however they were contacted.

    There are two independent records of contact: applications joined to their
    job (everything this tool sent) and `companies.last_contacted` (which also
    covers applications imported from Gmail's Sent folder, whose job_id is
    NULL). Reading both is what stops a manual application being treated as a
    fresh company.
    """
    keys: set[str] = set()
    for row in con.execute(
        """SELECT DISTINCT j.company_key FROM jobs j
           JOIN applications a ON a.job_id = j.id
           WHERE a.status = 'sent' AND a.sent_at > datetime('now', ?)""",
        (f"-{days} days",),
    ):
        if row["company_key"]:
            keys.add(row["company_key"])
    for row in con.execute(
        "SELECT company_key, last_contacted FROM companies "
        "WHERE last_contacted IS NOT NULL"
    ):
        try:
            last = datetime.fromisoformat(row["last_contacted"].replace("Z", "+00:00"))
        except ValueError:
            continue
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - last).days
        if age < days:
            keys.add(row["company_key"])
    return keys


def upsert_job(con: sqlite3.Connection, job: dict) -> bool:
    """Insert or refresh a job. Returns True if this job is new to the DB."""
    ts = now_iso()
    key = company_key(job["company"])
    source_id = str(job["source_job_id"])
    already_known = (
        con.execute(
            "SELECT 1 FROM jobs WHERE source = ? AND source_job_id = ?",
            (job["source"], source_id),
        ).fetchone()
        is not None
    )
    con.execute(
        """
        INSERT INTO jobs (source, source_job_id, title, company, company_key,
                          hr_emails, apply_url, location, jd_text, posted_at,
                          closes_at, is_walk_in, walk_in_window,
                          first_seen, last_seen)
        VALUES (:source, :source_job_id, :title, :company, :company_key,
                :hr_emails, :apply_url, :location, :jd_text, :posted_at,
                :closes_at, :is_walk_in, :walk_in_window, :ts, :ts)
        ON CONFLICT (source, source_job_id) DO UPDATE SET
            title          = excluded.title,
            company        = excluded.company,
            company_key    = excluded.company_key,
            hr_emails      = COALESCE(NULLIF(excluded.hr_emails, ''), jobs.hr_emails),
            apply_url      = COALESCE(excluded.apply_url, jobs.apply_url),
            jd_text        = COALESCE(NULLIF(excluded.jd_text, ''), jobs.jd_text),
            closes_at      = COALESCE(excluded.closes_at, jobs.closes_at),
            walk_in_window = COALESCE(excluded.walk_in_window, jobs.walk_in_window),
            last_seen      = excluded.last_seen
        """,
        {
            "source": job["source"],
            "source_job_id": source_id,
            "title": job["title"],
            "company": job["company"],
            "company_key": key,
            "hr_emails": ",".join(job.get("hr_emails") or []),
            "apply_url": job.get("apply_url"),
            "location": job.get("location"),
            "jd_text": job.get("jd_text") or "",
            "posted_at": job.get("posted_at"),
            "closes_at": job.get("closes_at"),
            "is_walk_in": int(job.get("is_walk_in") or 0),
            "walk_in_window": job.get("walk_in_window"),
            "ts": ts,
        },
    )
    is_new = not already_known
    con.execute(
        """
        INSERT INTO companies (company_key, display_name, domain)
        VALUES (?, ?, ?)
        ON CONFLICT (company_key) DO UPDATE SET display_name = excluded.display_name
        """,
        (key, job["company"], job.get("domain")),
    )
    con.commit()
    return bool(is_new)


def existing_source_ids(con: sqlite3.Connection, source: str) -> set[str]:
    rows = con.execute(
        "SELECT source_job_id FROM jobs WHERE source = ?", (source,)
    ).fetchall()
    return {r["source_job_id"] for r in rows}


def ids_missing_details(con: sqlite3.Connection, source: str) -> set[str]:
    """Jobs we know about but whose description/HR email we never captured."""
    rows = con.execute(
        """SELECT source_job_id FROM jobs
           WHERE source = ? AND (jd_text IS NULL OR jd_text = '')""",
        (source,),
    ).fetchall()
    return {r["source_job_id"] for r in rows}
