"""upsert_job must not report a plain refresh as a new job.

The ON CONFLICT ... DO UPDATE path also reports rowcount == 1, which made
every re-scrape look like a flood of new postings.
"""

from __future__ import annotations

import pytest

from jobhunt import db


@pytest.fixture()
def tmp_db(tmp_path):
    return db.connect(str(tmp_path / "jobs.db"))


def _job(**over):
    job = {
        "source": "infopark",
        "source_job_id": "209/27253",
        "title": "System Engineer",
        "company": "NDimensionZ Solutions Pvt.Ltd.",
        "hr_emails": ["dona.mariam@ndimensionz.com"],
        "apply_url": "https://infopark.in/company-jobs/details/209/27253",
        "location": "Infopark Kochi Phase 1",
        "jd_text": "Linux System Engineer",
        "posted_at": "08-Dec-2026",
        "closes_at": "02-Jan-2027",
    }
    job.update(over)
    return job


def test_first_insert_is_new(tmp_db):
    assert db.upsert_job(tmp_db, _job()) is True


def test_second_upsert_is_not_new(tmp_db):
    db.upsert_job(tmp_db, _job())
    assert db.upsert_job(tmp_db, _job()) is False


def test_refresh_still_updates_fields(tmp_db):
    db.upsert_job(tmp_db, _job())
    db.upsert_job(tmp_db, _job(title="System Engineer (Linux)"))
    row = tmp_db.execute(
        "SELECT title FROM jobs WHERE source='infopark' AND source_job_id='209/27253'"
    ).fetchone()
    assert row["title"] == "System Engineer (Linux)"


def test_blank_hr_email_does_not_erase_a_known_one(tmp_db):
    db.upsert_job(tmp_db, _job())
    db.upsert_job(tmp_db, _job(hr_emails=[]))
    row = tmp_db.execute(
        "SELECT hr_emails FROM jobs WHERE source='infopark' AND source_job_id='209/27253'"
    ).fetchone()
    assert row["hr_emails"] == "dona.mariam@ndimensionz.com"
