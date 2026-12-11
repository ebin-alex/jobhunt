"""Infopark listing parsing. No network."""

from __future__ import annotations

from bs4 import BeautifulSoup

from jobhunt.scrape_infopark import _card_rows, _is_expired, _parse_date, _table_rows

CARD_HTML = """
<div class="col-12 col-sm-6 col-md-6">
  <div class="company-area job-area">
    <div class="d-flex gap-3">
      <div class="job-comp-logo"><img src="logo.png" alt="NDimensionZ"></div>
      <div class="job-dtl">
        <p class="comp-name" title="System Engineer">System Engineer</p>
        <p class="job-comp-name" title="NDimensionZ Solutions Pvt.Ltd.">NDimensionZ Solutions Pvt.Ltd.</p>
      </div>
    </div>
    <ul class="job-dtl">
      <li class="w-100"><img src="location.svg" alt="icon"><span class="text-truncate">Infopark Kochi Phase 1</span></li>
    </ul>
    <ul class="job-dtl job-meta-row">
      <li><img src="job.svg" alt="icon"><span>0.6 - 1 years</span></li>
      <li><img src="offline.svg" alt="icon"><span>Hybrid</span></li>
    </ul>
    <div class="job-des">
      <span>Created Date: 08-Dec-2026</span>
      <span>End Date: 02-Jan-2027</span>
    </div>
    <p class="job-desc-clamp">JOB DESCRIPTION: Linux System Engineer (Fresher) Basic knowledge of...</p>
    <div class="d-flex justify-content-end">
      <a href="https://infopark.in/company-jobs/details/209/27253" class="job-apply">
        <span class="purple hover-green trns">Apply Now</span>
      </a>
    </div>
  </div>
</div>
"""

TABLE_HTML = """
<table>
  <tr>
    <td>08-Dec-2026</td>
    <td>System Engineer</td>
    <td>NDimensionZ Solutions</td>
    <td>02-Jan-2027</td>
    <td><a href="https://infopark.in/company-jobs/details/209/27253">Details</a></td>
  </tr>
</table>
"""


def test_card_layout_is_parsed():
    rows = _card_rows(BeautifulSoup(CARD_HTML, "html.parser"))
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "System Engineer"
    assert row["company"] == "NDimensionZ Solutions Pvt.Ltd."
    assert row["posted_at"] == "08-Dec-2026"
    assert row["closes_at"] == "02-Jan-2027"
    assert row["location"] == "Infopark Kochi Phase 1"
    assert row["source_job_id"] == "209/27253"


def test_table_layout_still_works():
    rows = _table_rows(BeautifulSoup(TABLE_HTML, "html.parser"))
    assert len(rows) == 1
    assert rows[0]["title"] == "System Engineer"
    assert rows[0]["source_job_id"] == "209/27253"


def test_cards_take_precedence_and_are_not_duplicated():
    html = CARD_HTML + TABLE_HTML
    soup = BeautifulSoup(html, "html.parser")
    rows = _card_rows(soup) or _table_rows(soup)
    assert len(rows) == 1


def test_new_jobs_url_scheme_is_parsed():
    """Infopark moved Apply links to /jobs/<company>/<title> and left the old
    numeric link commented out; the numeric id must still win for dedupe."""
    html = CARD_HTML.replace(
        '<a href="https://infopark.in/company-jobs/details/209/27253" class="job-apply">',
        '<!--<a href="https://infopark.in/company-jobs/details/209/27253" class="job-apply">-->'
        '<a class="job-apply" href="https://infopark.in/jobs/ndimensionz/system-engineer">',
    )
    rows = _card_rows(BeautifulSoup(html, "html.parser"))
    assert len(rows) == 1
    assert rows[0]["source_job_id"] == "209/27253"
    assert rows[0]["url"] == "https://infopark.in/jobs/ndimensionz/system-engineer"


def test_slug_is_used_when_no_legacy_id_exists():
    html = CARD_HTML.replace(
        '<a href="https://infopark.in/company-jobs/details/209/27253" class="job-apply">',
        '<a class="job-apply" href="https://infopark.in/jobs/ndimensionz/system-engineer">',
    )
    rows = _card_rows(BeautifulSoup(html, "html.parser"))
    assert len(rows) == 1
    assert rows[0]["source_job_id"] == "ndimensionz/system-engineer"


def test_card_without_an_apply_link_is_skipped():
    broken = CARD_HTML.replace('class="job-apply"', 'class="job-apply-disabled"')
    assert _card_rows(BeautifulSoup(broken, "html.parser")) == []


def test_empty_page_yields_nothing():
    assert _card_rows(BeautifulSoup("<html><body></body></html>", "html.parser")) == []


def test_dates_parse_in_both_formats():
    assert _parse_date("08-Dec-2026").isoformat() == "2026-12-08"
    assert _parse_date("08-12-2026").isoformat() == "2026-12-08"
    assert _parse_date("") is None
    assert _parse_date("not a date") is None


def test_closed_postings_are_treated_as_expired():
    from datetime import date

    today = date(2026, 12, 9)
    assert _is_expired({"closes_at": "19-Sep-2025"}, today) is True
    assert _is_expired({"closes_at": "31-Dec-2026"}, today) is False
    assert _is_expired({"closes_at": "09-Dec-2026"}, today) is False


def test_undated_rows_are_not_dropped():
    from datetime import date

    assert _is_expired({"closes_at": ""}, date(2026, 12, 9)) is False
    assert _is_expired({"closes_at": "garbage"}, date(2026, 12, 9)) is False
