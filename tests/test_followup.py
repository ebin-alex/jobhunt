"""Business-day maths and subject parsing. No network."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from jobhunt import followup, profile
from jobhunt.followup import _parse_role, business_days_between


def _fake_profile():
    return profile.Profile(
        name="Test User", email="t@example.com", phone="", location="",
        headline="", linkedin="", github="", notice_period="", expected_ctc="",
        relocate="", last_working_day="", resume_dir=Path("."),
    )


def test_business_days_skips_weekends():
    # Fri 2026-12-04 -> Mon 2026-12-07 is one business day.
    assert business_days_between(date(2026, 12, 4), date(2026, 12, 7)) == 1


def test_business_days_full_week():
    # Mon -> Mon is five business days.
    assert business_days_between(date(2026, 12, 7), date(2026, 12, 14)) == 5


def test_business_days_same_day_is_zero():
    day = date(2026, 12, 7)
    assert business_days_between(day, day) == 0


def test_business_days_end_before_start_is_zero():
    assert business_days_between(date(2026, 12, 14), date(2026, 12, 7)) == 0


def test_minimum_wait_is_five_business_days():
    assert followup.MIN_BUSINESS_DAYS == 5


def test_maximum_wait_is_twenty_one_business_days():
    assert followup.MAX_BUSINESS_DAYS == 21


def test_role_is_parsed_from_subject(monkeypatch):
    monkeypatch.setattr(profile, "_cached", _fake_profile())
    assert _parse_role("Application for System Administrator - Test User") == (
        "System Administrator"
    )
    assert _parse_role("Job Vacancy Inquiry - NOC Engineer position") == "NOC Engineer"


def test_role_parsing_falls_back_when_subject_is_empty(monkeypatch):
    monkeypatch.setattr(profile, "_cached", _fake_profile())
    assert _parse_role("") == "the advertised role"
