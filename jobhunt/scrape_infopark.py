"""Infopark scraper.

Infopark has no JSON API: the job list is a server-rendered HTML table with
20 items per page, and each detail page carries the JD plus (usually) one or
more HR email addresses as mailto links or plain text.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import db, http
from . import emails as emails_mod

BASE = "https://infopark.in"
LIST_URL = BASE + "/companies-job"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_listing_page(page: int) -> tuple[list[dict], int]:
    """Return the job rows on a page plus the highest page number seen."""
    resp = http.get(f"{LIST_URL}?page={page}")
    if resp.status_code != 200:
        return [], page
    soup = BeautifulSoup(resp.text, "html.parser")

    rows: list[dict] = []
    for link in soup.select('a[href*="/company-jobs/details/"]'):
        href = link.get("href") or ""
        tr = link.find_parent("tr")
        if not tr:
            continue
        cells = [_clean(td.get_text(" ")) for td in tr.find_all("td")]
        if len(cells) < 4:
            continue
        # cells: posted date | title | company | last date to apply | Details
        rows.append(
            {
                "posted_at": cells[0],
                "title": cells[1],
                "company": cells[2],
                "closes_at": cells[3],
                "url": urljoin(BASE, href),
                "source_job_id": href.rstrip("/").split("/company-jobs/details/")[-1],
            }
        )

    # Discover the real last page from the pagination links.
    last_page = page
    for a in soup.select('a[href*="companies-job?page="]'):
        m = re.search(r"page=(\d+)", a.get("href") or "")
        if m:
            last_page = max(last_page, int(m.group(1)))
    return rows, last_page


def _parse_detail(url: str) -> tuple[list[str], str]:
    """Return (emails, jd_text) for a detail page."""
    resp = http.get(url)
    if resp.status_code != 200:
        return [], ""
    soup = BeautifulSoup(resp.text, "html.parser")

    emails: list[str] = []
    for a in soup.select('a[href^="mailto:"]'):
        addr = (a.get("href") or "").replace("mailto:", "").split("?")[0].strip()
        emails.append(addr.lower())
    for addr in EMAIL_RE.findall(soup.get_text(" ")):
        emails.append(addr.lower())

    cleaned: list[str] = []
    for addr in emails:
        addr = addr.strip(".,;:")
        if addr not in cleaned:
            cleaned.append(addr)

    text = _clean(soup.get_text(" "))
    # Drop the shared chrome: keep only the middle of the page.
    if "Career Opportunities" in text:
        text = text.split("Career Opportunities", 1)[1]
    if "About Infopark" in text:
        text = text.split("About Infopark", 1)[0]

    return emails_mod.sort_emails(cleaned), text.strip()


def scrape(con, *, fetch_details: bool = True, max_pages: int | None = None) -> dict:
    known = db.existing_source_ids(con, "infopark")
    needs_details = db.ids_missing_details(con, "infopark")
    stats = {"seen": 0, "new": 0, "details_fetched": 0, "errors": 0}

    page = 1
    last_page = 1
    while True:
        rows, discovered = _parse_listing_page(page)
        last_page = max(last_page, discovered)
        if not rows:
            break

        for row in rows:
            stats["seen"] += 1
            job = {
                "source": "infopark",
                "source_job_id": row["source_job_id"],
                "title": row["title"],
                "company": row["company"],
                "apply_url": row["url"],
                "location": "Infopark, Kochi",
                "posted_at": row["posted_at"],
                "closes_at": row["closes_at"],
                "is_walk_in": 0,
                "walk_in_window": None,
                "hr_emails": [],
                "jd_text": "",
            }

            if fetch_details and (
                row["source_job_id"] not in known
                or row["source_job_id"] in needs_details
            ):
                try:
                    emails, jd = _parse_detail(row["url"])
                    stats["details_fetched"] += 1
                    job["hr_emails"] = emails
                    job["jd_text"] = jd
                except Exception:
                    stats["errors"] += 1
                http.throttle(0.3)

            if db.upsert_job(con, job):
                stats["new"] += 1

        if max_pages and page >= max_pages:
            break
        if page >= last_page:
            break
        page += 1
        http.throttle(0.3)

    return stats
