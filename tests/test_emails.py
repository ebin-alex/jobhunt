"""HR address filtering and ranking. No network."""

from __future__ import annotations

from jobhunt.emails import best_email, is_hr_mailbox, is_usable, sort_emails


def test_careers_is_preferred_over_info():
    ranked = sort_emails(["info@acme.com", "careers@acme.com"])
    assert ranked[0] == "careers@acme.com"


def test_preference_order():
    ranked = sort_emails(
        ["info@acme.com", "hr@acme.com", "careers@acme.com", "jobs@acme.com"]
    )
    assert ranked[:3] == ["careers@acme.com", "hr@acme.com", "jobs@acme.com"]


def test_duplicates_are_removed():
    assert sort_emails(["hr@acme.com", "HR@acme.com", "hr@acme.com"]) == [
        "hr@acme.com"
    ]


def test_noreply_is_rejected():
    assert not is_usable("noreply@acme.com")
    assert not is_usable("no-reply@acme.com")
    assert not is_usable("postmaster@acme.com")


def test_platform_domains_are_rejected():
    assert not is_usable("abc123@sentry.io")
    assert not is_usable("jobs@technopark.in")


def test_image_extensions_are_rejected():
    assert not is_usable("logo@acme.png")


def test_strict_mode_keeps_only_hr_mailboxes():
    ranked = sort_emails(
        ["marketing@acme.com", "careers@acme.com", "founder@acme.com"],
        strict=True,
    )
    assert ranked == ["careers@acme.com"]


def test_is_hr_mailbox_matches_prefixes():
    assert is_hr_mailbox("careers@acme.com")
    assert is_hr_mailbox("recruitment@acme.com")
    assert is_hr_mailbox("talent.acquisition@acme.com")
    assert not is_hr_mailbox("founder@acme.com")


def test_best_email_accepts_comma_separated_string():
    assert best_email("info@acme.com, careers@acme.com") == "careers@acme.com"


def test_best_email_returns_none_for_junk():
    assert best_email("not-an-address") is None
    assert best_email([]) is None
