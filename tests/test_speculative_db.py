"""Speculative candidate selection against a throwaway database."""

from __future__ import annotations

import sqlite3

import pytest

from jobhunt import speculative

SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, title TEXT, company TEXT, company_key TEXT,
    hr_emails TEXT, jd_text TEXT, score REAL, status TEXT
);
CREATE TABLE companies (
    company_key TEXT UNIQUE, display_name TEXT, contact_count INTEGER DEFAULT 0,
    last_contacted TEXT
);
CREATE TABLE applications (
    id INTEGER PRIMARY KEY, job_id INTEGER, to_addr TEXT, status TEXT, sent_at TEXT
);
"""

INFRA_JD = "linux aws docker datacenter kubernetes noc"


@pytest.fixture()
def con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    c.executemany(
        "INSERT INTO jobs (title, company, company_key, hr_emails, jd_text, score) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("Sales Executive", "Alpha Systems", "alphasystems", "hr@alphasystems.com", INFRA_JD, 10.0),
            ("Content Writer", "Beta Networks", "betanetworks", "hr@betanetworks.com", INFRA_JD, 12.0),
            ("Marketing Lead", "Gamma Cloud", "gammacloud", "hr@gammacloud.com", INFRA_JD, 5.0),
        ],
    )
    yield c
    c.close()


def test_companies_with_infra_but_no_matching_role_are_candidates(con):
    names = {c["company"] for c in speculative.candidates(con)}
    assert names == {"Alpha Systems", "Beta Networks", "Gamma Cloud"}


def test_an_already_drafted_address_is_not_offered_again(con):
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (NULL, 'hr@alphasystems.com', 'draft', NULL)"
    )
    names = {c["company"] for c in speculative.candidates(con)}
    assert names == {"Beta Networks", "Gamma Cloud"}


def test_limit_counts_new_drafts_not_already_drafted_ones(con):
    # Regression: --limit used to slice the raw ranking, so a limit smaller than
    # the number of already-drafted companies produced zero new drafts.
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (NULL, 'hr@alphasystems.com', 'sent', NULL)"
    )
    con.execute(
        "INSERT INTO applications (job_id, to_addr, status, sent_at) "
        "VALUES (NULL, 'hr@betanetworks.com', 'draft', NULL)"
    )
    picked = speculative.candidates(con, limit=1)
    assert [c["company"] for c in picked] == ["Gamma Cloud"]


def test_a_recently_contacted_company_is_skipped(con):
    con.execute(
        "INSERT INTO companies (company_key, display_name, last_contacted) "
        "VALUES ('betanetworks', 'Beta Networks', datetime('now'))"
    )
    names = [c["company"] for c in speculative.candidates(con)]
    assert "Beta Networks" not in names
