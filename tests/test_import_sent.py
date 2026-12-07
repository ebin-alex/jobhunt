"""Imported-application bookkeeping. In-memory SQLite, no mailbox, no network."""

from __future__ import annotations

import sqlite3

import pytest

from jobhunt import db
from jobhunt.import_sent import _domain_label, backfill_company_contacts, resolve_company_key

SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, company_key TEXT, status TEXT
);
CREATE TABLE applications (
    id INTEGER PRIMARY KEY, job_id INTEGER, to_addr TEXT, status TEXT,
    sent_at TEXT, message_id TEXT
);
CREATE TABLE companies (
    company_key TEXT UNIQUE, display_name TEXT, contact_count INTEGER DEFAULT 0,
    last_contacted TEXT
);
"""


@pytest.fixture()
def con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    c.executemany(
        "INSERT INTO companies (company_key, display_name) VALUES (?, ?)",
        [
            ("simelabs", "Simelabs - An Astek Company"),
            ("mobatiatechnology", "Mobatia Technology (P) Ltd"),
            ("nexomiratechnologies", "Nexomira Technologies Pvt Ltd"),
            ("hashroottechnologies", "HashRoot Technologies Pvt Ltd"),
        ],
    )
    yield c
    c.close()


def test_domain_label_drops_mail_subdomains():
    assert _domain_label("hr@simelabs.com") == "simelabs"
    assert _domain_label("careers@mail.simelabs.com") == "simelabs"
    assert _domain_label("nonsense") == ""


def test_resolve_matches_a_known_company(con):
    assert resolve_company_key(con, "hr@simelabs.com") == "simelabs"
    assert resolve_company_key(con, "hr@mobatia.com") == "mobatiatechnology"


def test_resolve_declines_to_guess(con):
    assert resolve_company_key(con, "hr@someunknowncompany.in") is None
    assert resolve_company_key(con, "hr@tcs.com") is None


def test_backfill_marks_imported_companies_as_contacted(con):
    con.executemany(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) VALUES (NULL, ?, 'sent', ?)",
        [
            ("hr@mobatia.com", "2026-11-30T09:00:00+00:00"),
            ("hr@nexomira.com", "2026-11-28T09:00:00+00:00"),
            ("hr@nowhere.in", "2026-11-28T09:00:00+00:00"),
        ],
    )
    assert backfill_company_contacts(con, write=True) == 2
    rows = {
        r["company_key"]: r["last_contacted"]
        for r in con.execute("SELECT company_key, last_contacted FROM companies")
    }
    assert rows["mobatiatechnology"] == "2026-11-30T09:00:00+00:00"
    assert rows["nexomiratechnologies"] == "2026-11-28T09:00:00+00:00"


def test_backfill_never_moves_a_contact_date_backwards(con):
    con.execute(
        "UPDATE companies SET last_contacted = ? WHERE company_key = 'mobatiatechnology'",
        ("2026-12-06T10:00:00+00:00",),
    )
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (NULL, 'hr@mobatia.com', 'sent', '2026-11-30T09:00:00+00:00')"
    )
    backfill_company_contacts(con, write=True)
    row = con.execute(
        "SELECT last_contacted FROM companies WHERE company_key = 'mobatiatechnology'"
    ).fetchone()
    assert row["last_contacted"] == "2026-12-06T10:00:00+00:00"


def test_contacted_within_sees_both_records_of_contact(con):
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    con.execute(
        "INSERT INTO jobs (id, company_key) VALUES (1, 'simelabs')"
    )
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (1, 'hr@simelabs.com', 'sent', ?)",
        (today,),
    )
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (NULL, 'hr@mobatia.com', 'sent', ?)",
        (today,),
    )
    con.execute(
        "UPDATE companies SET last_contacted = ? WHERE company_key = 'mobatiatechnology'",
        (today,),
    )
    contacted = db.contacted_within(con, 60)
    assert "simelabs" in contacted  # via the job join
    assert "mobatiatechnology" in contacted  # via the companies row
    assert "nexomiratechnologies" not in contacted


def test_contacted_within_ignores_old_contacts(con):
    con.execute(
        "UPDATE companies SET last_contacted = '2025-01-01T00:00:00+00:00' "
        "WHERE company_key = 'simelabs'"
    )
    assert db.contacted_within(con, 60) == set()
