"""Subject and company-name cleaning. No network."""

from __future__ import annotations

from jobhunt.compose import clean_title, family_for, prose_company


def test_gender_noise_is_removed():
    assert clean_title("TECHNICAL SUPPORT ENGINEER- MALE & FEMALE") == (
        "Technical Support Engineer"
    )


def test_experience_band_is_removed():
    assert clean_title("Linux Admin (0-2 YRS EXP)") == "Linux Admin"
    assert clean_title("DevOps Engineer | 2-4 Years Experience") == "DevOps Engineer"


def test_urgency_noise_is_removed():
    assert clean_title("NOC Engineer - Immediate Joiner") == "NOC Engineer"
    assert clean_title("Urgent Hiring - System Administrator") == "System Administrator"


def test_remote_and_shift_noise_is_removed():
    assert clean_title("Cloud Support Engineer - Remote") == "Cloud Support Engineer"


def test_acronyms_are_preserved():
    assert clean_title("AWS CLOUD ENGINEER") == "AWS Cloud Engineer"
    assert clean_title("NOC ENGINEER L2") == "NOC Engineer L2"


def test_already_clean_title_is_unchanged():
    assert clean_title("Linux Systems Administrator") == "Linux Systems Administrator"


def test_empty_title_falls_back_to_raw():
    assert clean_title("") == ""
    assert clean_title("   ") == ""


def test_legal_suffixes_are_stripped():
    assert prose_company("Acme Systems (P) Ltd") == "Acme Systems"
    assert prose_company("Acme Technologies Pvt. Ltd.") == "Acme Technologies"
    assert prose_company("Acme LLP") == "Acme"
    assert prose_company("Acme Inc") == "Acme"


def test_prose_company_keeps_name_when_nothing_to_strip():
    assert prose_company("Infopark") == "Infopark"
    assert prose_company("") == ""


def test_family_for_picks_role_family():
    assert family_for("Linux Administrator") == "linux-admin"
    assert family_for("NOC Engineer") == "noc"
    assert family_for("Cloud Support Engineer") == "cloud-support"
    assert family_for("Technical Support Engineer") == "tech-support"
    assert family_for("Network Engineer") == "network"


def test_family_for_falls_back_to_linux_admin():
    assert family_for("Something Entirely Unrelated") == "linux-admin"
