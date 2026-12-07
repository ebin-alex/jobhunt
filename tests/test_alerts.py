"""Naukri alert-email parsing. No network, no mailbox."""

from __future__ import annotations

from datetime import date

from jobhunt import alerts
from jobhunt.alerts import (
    company_from_slug,
    fix_title,
    locations_from_slug,
    parse_naukri_alert,
    posted_on,
)

CARD = """
<td class="job-card">
  <table class="job-card-inner">
    <tr>
      <td class="job-title-cell">
        <a class="job-title-link"
           href="{url}">
          <span class="job-title-text">{title}</span>
        </a>
      </td>
    </tr>
    <tr><td>{company} 3.7</td></tr>
    <tr><td>{location}</td><td>{ctc}</td></tr>
  </table>
</td>
"""


def _alert(*cards: str) -> str:
    return "<html><body><table>" + "".join(cards) + "</table></body></html>"


SINGLE = _alert(
    CARD.format(
        url="https://www.naukri.com/jd/job-listings-server-administration-micro-labs-bengaluru-2-to-5-years-051226",
        title="Server Administration",
        company="Micro Labs",
        location="Bengaluru",
        ctc="Not disclosed",
    )
)

MULTI_LOCATION = _alert(
    CARD.format(
        url="https://www.naukri.com/jd/job-listings-infosys-technical-support-specialist-pioneer-placement-services-pune-bengaluru-mumbai-all-areas-1-to-6-years-120526",
        title="Infosys - Technical support Specialist",
        company="Pioneer Placement Services",
        location="Pune, Bengaluru, Mumbai",
        ctc="5-7 Lacs PA",
    )
)


def test_posted_date_is_read_from_the_code():
    assert posted_on("041226") == date(2026, 12, 4)
    assert posted_on("051226") == date(2026, 12, 5)
    assert posted_on("120526") == date(2026, 5, 12)


def test_invalid_date_code_is_none():
    assert posted_on("999999") is None
    assert posted_on("") is None
    assert posted_on("0412") is None


def test_company_is_peeled_from_the_slug():
    assert (
        company_from_slug(
            "It Support Engineer",
            "it-support-engineer-vehant-technologies-bengaluru",
        )
        == "Vehant Technologies"
    )
    assert (
        company_from_slug(
            "Server Administration",
            "server-administration-micro-labs-bengaluru",
        )
        == "Micro Labs"
    )


def test_multi_location_slug_still_yields_the_company():
    assert (
        company_from_slug(
            "Infosys - Technical support Specialist",
            "infosys-technical-support-specialist-pioneer-placement-services-"
            "pune-bengaluru-mumbai-all-areas",
        )
        == "Pioneer Placement Services"
    )


def test_locations_survive_after_the_company():
    assert (
        locations_from_slug(
            "Infosys - Technical support Specialist",
            "infosys-technical-support-specialist-pioneer-placement-services-"
            "pune-bengaluru-mumbai-all-areas",
        )
        == "Pune, Bengaluru, Mumbai, All Areas"
    )


def test_it_acronym_is_restored():
    assert fix_title("It Support Engineer") == "IT Support Engineer"
    assert fix_title("Linux Administrator") == "Linux Administrator"


def test_single_card_is_parsed_completely():
    jobs = parse_naukri_alert(SINGLE)
    assert len(jobs) == 1
    job = jobs[0]
    assert job["title"] == "Server Administration"
    assert job["company"] == "Micro Labs"
    assert job["location"] == "Bengaluru"
    assert job["exp_lo"] == 2
    assert job["exp_hi"] == 5
    assert job["posted"] == date(2026, 12, 5)
    assert job["ctc"] == "Not disclosed"
    assert job["url"].startswith("https://www.naukri.com/jd/")


def test_ctc_range_is_extracted():
    jobs = parse_naukri_alert(MULTI_LOCATION)
    assert jobs[0]["ctc"] == "5-7 Lacs PA"
    assert jobs[0]["exp_lo"] == 1
    assert jobs[0]["exp_hi"] == 6


def test_empty_html_yields_nothing():
    assert parse_naukri_alert("") == []
    assert parse_naukri_alert("<html><body>no cards here</body></html>") == []


def test_card_without_a_naukri_job_url_is_ignored():
    html = _alert(
        CARD.format(
            url="https://www.naukri.com/some/other/page",
            title="Not a job",
            company="X",
            location="Y",
            ctc="",
        )
    )
    assert parse_naukri_alert(html) == []


def test_postings_without_an_experience_band_still_parse():
    html = _alert(
        CARD.format(
            url="https://www.naukri.com/jd/job-listings-noc-engineer-acme-networks-bengaluru-041226",
            title="NOC Engineer",
            company="Acme Networks",
            location="Bengaluru",
            ctc="Not disclosed",
        )
    )
    jobs = parse_naukri_alert(html)
    assert len(jobs) == 1
    assert jobs[0]["exp_lo"] is None
    assert jobs[0]["company"] == "Acme Networks"
    assert jobs[0]["posted"] == date(2026, 12, 4)


def test_location_tokens_are_not_mistaken_for_company_names():
    assert alerts.LOCATION_TOKENS.isdisjoint({"micro", "labs", "vehant"})
