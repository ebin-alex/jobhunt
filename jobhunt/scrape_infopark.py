"""Infopark scraper.

Infopark has no JSON API: the job list is a server-rendered HTML table with
20 items per page, and each detail page carries the JD plus (usually) one or
more HR email addresses as mailto links or plain text.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import db, http
from . import emails as emails_mod

BASE = "https://infopark.in"
LIST_URL = BASE + "/companies-job"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_date(text: str) -> date | None:
    """Infopark writes dates as 08-Dec-2026 (and sometimes 08-12-2026)."""
    raw = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _is_expired(row: dict, today: date) -> bool:
    """Closed postings stay on the board for years; they are not leads."""
    closes = _parse_date(row.get("closes_at", ""))
    return closes is not None and closes < today


def _card_rows(soup) -> list[dict]:
    """Current markup: one <div class="company-area job-area"> per posting.

    Infopark replaced the old job table with these cards, which is why the
    table-only parser silently returned nothing and missed every new posting.
    """
    rows: list[dict] = []
    for card in soup.select(".job-area"):
        title_el = card.select_one(".comp-name")
        company_el = card.select_one(".job-comp-name")
        link = card.select_one("a.job-apply")
        href = (link.get("href") if link else "") or ""
        if not title_el or not company_el or not href:
            continue
        # Apply links now point at /jobs/<company-slug>/<title-slug>. The older
        # /company-jobs/details/<id>/<id> form still serves the same page and is
        # kept as a commented-out remnant inside the card, so prefer its numeric
        # id for stable dedupe across the two schemes.
        if "/jobs/" not in href and "/company-jobs/details/" not in href:
            continue
        legacy = re.search(r"company-jobs/details/(\d+/\d+)", str(card))
        source_job_id = (
            legacy.group(1)
            if legacy
            else href.rstrip("/").split("/jobs/")[-1]
        )

        text = _clean(card.get_text(" "))
        created = re.search(r"Created Date:\s*([0-9]{2}-[A-Za-z]{3}-[0-9]{4})", text)
        ends = re.search(r"End Date:\s*([0-9]{2}-[A-Za-z]{3}-[0-9]{4})", text)
        place = card.select_one("li span.text-truncate")

        rows.append(
            {
                "posted_at": created.group(1) if created else "",
                "title": _clean(title_el.get_text(" ")),
                "company": _clean(company_el.get_text(" ")),
                "closes_at": ends.group(1) if ends else "",
                "location": _clean(place.get_text(" ")) if place else "",
                "url": urljoin(BASE, href),
                "source_job_id": source_job_id,
            }
        )
    return rows


def _table_rows(soup) -> list[dict]:
    """Older markup: a table with the detail link in the last cell."""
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
                "location": "",
                "url": urljoin(BASE, href),
                "source_job_id": href.rstrip("/").split("/company-jobs/details/")[-1],
            }
        )
    return rows


def _parse_listing_page(page: int) -> tuple[list[dict], int]:
    """Return the job rows on a page plus the highest page number seen."""
    resp = http.get(f"{LIST_URL}?page={page}")
    if resp.status_code != 200:
        return [], page
    soup = BeautifulSoup(resp.text, "html.parser")

    rows = _card_rows(soup) or _table_rows(soup)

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
    for marker in ("Job Summary", "Career Opportunities"):
        if marker in text:
            text = text.split(marker, 1)[1]
            break
    for stop in ("If this opportunity aligns", "About Infopark"):
        if stop in text:
            text = text.split(stop, 1)[0]
            break
    # The site repeats the description as escaped HTML; keep the readable copy.
    if "<p>" in text:
        text = text.split("<p>", 1)[0]

    return emails_mod.sort_emails(cleaned), text.strip()


def scrape(con, *, fetch_details: bool = True, max_pages: int | None = None) -> dict:
    known = db.existing_source_ids(con, "infopark")
    needs_details = db.ids_missing_details(con, "infopark")
    stats = {"seen": 0, "new": 0, "details_fetched": 0, "errors": 0, "expired": 0}
    today = date.today()

    page = 1
    expired_streak = 0
    while True:
        rows, _discovered = _parse_listing_page(page)
        if not rows:
            break

        page_expired = 0
        for row in rows:
            stats["seen"] += 1
            if _is_expired(row, today):
                stats["expired"] += 1
                page_expired += 1
                continue
            job = {
                "source": "infopark",
                "source_job_id": row["source_job_id"],
                "title": row["title"],
                "company": row["company"],
                "apply_url": row["url"],
                "location": row.get("location") or "Infopark, Kochi",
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
        # Newest postings come first, so a run of fully-expired pages means we
        # have reached the historical archive and nothing below is live.
        expired_streak = expired_streak + 1 if page_expired == len(rows) else 0
        if expired_streak >= 3:
            break
        # Do not trust the "last page" hint: the pagination widget shows
        # "1 2 3 4 5 ... Next", so it under-reports the real end. Keep going
        # until a page comes back empty.
        page += 1
        http.throttle(0.3)

    return stats
