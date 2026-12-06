"""Scoring and hard filters. No network, no database."""

from __future__ import annotations

import pytest

from jobhunt.match import _years_required, score_job

LINUX_JD = """
We are hiring a Linux Administrator to manage a fleet of production servers.
You will work with RHEL, Ubuntu, AWS, Zabbix, nginx, DNS and IPMI/iDRAC.
Freshers with strong fundamentals are welcome; 0-2 years experience preferred.
"""


def test_strong_linux_match_is_kept():
    score, reason, verdict = score_job(
        "Linux Administrator", "Acme Hosting", LINUX_JD, None
    )
    assert verdict == "keep"
    assert score >= 45
    assert "linux-admin" in reason


def test_seniority_in_title_is_dropped():
    score, reason, verdict = score_job(
        "Senior Linux Administrator", "Acme Hosting", LINUX_JD, None
    )
    assert verdict == "drop"
    assert score == 0
    assert "seniority" in reason


@pytest.mark.parametrize(
    "title",
    [
        "Junior Presales Engineer",
        "Solution Architect - Cloud",
        "Enterprise Architect",
        "Product Manager",
        "Scrum Master",
        "Business Analyst",
        "Sales Executive - IT Hardware",
        "Android Developer",
        "QA Engineer",
    ],
)
def test_off_profile_titles_are_dropped(title):
    score, reason, verdict = score_job(title, "Acme", LINUX_JD, None)
    assert verdict == "drop"
    assert score == 0
    # Architect/manager titles can trip the seniority filter first; both are
    # correct rejections, so either reason is acceptable.
    assert "off-profile" in reason or "seniority" in reason


def test_required_experience_above_three_years_is_dropped():
    jd = "Minimum 8 years experience managing Linux servers in production."
    score, reason, verdict = score_job("Linux Administrator", "Acme", jd, None)
    assert verdict == "drop"
    assert "8+ years" in reason


def test_company_history_years_do_not_disqualify():
    jd = "Acme has been in business for 20 years. You will manage Linux servers."
    assert _years_required(jd) is None


def test_experience_band_is_read():
    assert _years_required("2-4 years experience required") == 2
    assert _years_required("minimum 5 years of experience") == 5


def test_closing_date_in_the_past_is_dropped():
    score, reason, verdict = score_job(
        "Linux Administrator", "Acme", LINUX_JD, "01 Jan 2020"
    )
    assert verdict == "drop"
    assert "closing date" in reason


def test_security_role_scores_below_core_linux_role():
    """The security family is capped lower than linux-admin on purpose."""
    jd = "Linux, AWS, Zabbix, nginx, DNS, IPMI, iDRAC, RHEL, Ubuntu, fresher."
    security, _, _ = score_job("Security Analyst", "Acme", jd, None)
    linux, _, _ = score_job("Linux Administrator", "Acme", jd, None)
    assert security < linux


def test_security_title_points_are_capped_at_thirty():
    """Even with a perfect skill overlap, the title part cannot exceed 30."""
    jd = " ".join(
        [
            "linux", "aws", "zabbix", "nginx", "dns", "ipmi", "idrac", "ilo",
            "rhel", "ubuntu", "debian", "vmware", "proxmox", "tcp/ip", "vlan",
            "bash", "python", "ansible", "nagios", "snmp", "pxe", "dhcp",
            "fresher", "0-2 years",
        ]
    )
    score, _, _ = score_job("SOC Analyst", "Acme", jd, None)
    # 30 title + 40 skills + 15 experience
    assert score <= 85
