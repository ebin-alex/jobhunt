"""Technopark scraper.

Data source: the public JSON API that powers technopark.in/job-search
(`/api/paginated-jobs`), plus the per-job detail page whose Inertia
`data-page` payload carries `contact_email` and the full description.
"""

from __future__ import annotations

import html
import json
import re

from . import db, http
from . import emails as emails_mod

BASE = "https://technopark.in"
LIST_API = BASE + "/api/paginated-jobs"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def _text_from_html(fragment: str | None) -> str:
    if not fragment:
        return ""
    txt = re.sub(r"<[^>]+>", " ", fragment)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _detail(job_id: int, title: str) -> dict:
    """Fetch a job detail page and pull the structured payload out of it."""
    url = f"{BASE}/job-details/{job_id}?job={requests_quote(title)}"
    resp = http.get(url)
    if resp.status_code != 200:
        return {}
    m = re.search(r'data-page="([\s\S]*?)"\s*>', resp.text)
    if not m:
        return {}
    raw = html.unescape(m.group(1))
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    listing = payload.get("props", {}).get("jobListing") or {}
    return listing


def requests_quote(value: str) -> str:
    from urllib.parse import quote

    return quote(value or "")


def _collect_emails(listing: dict) -> list[str]:
    found: list[str] = []
    primary = (listing.get("contact_email") or "").strip()
    if primary:
        found.append(primary)
    for field in ("job_description", "preferred_skills", "description"):
        found.extend(EMAIL_RE.findall(listing.get(field) or ""))
    return emails_mod.sort_emails(found)


def scrape(con, *, fetch_details: bool = True, max_pages: int | None = None) -> dict:
    """Walk every page of the listing API and upsert jobs."""
    known = db.existing_source_ids(con, "technopark")
    needs_details = db.ids_missing_details(con, "technopark")
    stats = {"seen": 0, "new": 0, "details_fetched": 0, "errors": 0}

    page = 1
    while True:
        if max_pages and page > max_pages:
            break
        resp = http.get(f"{LIST_API}?page={page}&search=&type=")
        if resp.status_code != 200:
            break
        try:
            payload = resp.json()
        except ValueError:
            break

        rows = payload.get("data") or []
        if not rows:
            break

        for row in rows:
            stats["seen"] += 1
            job_id = row.get("id")
            company = (row.get("company") or {}).get("company") or "Unknown"
            title = row.get("job_title") or ""

            job = {
                "source": "technopark",
                "source_job_id": job_id,
                "title": title,
                "company": company,
                "apply_url": f"{BASE}/job-details/{job_id}",
                "location": "Technopark, Trivandrum",
                "posted_at": row.get("posted_date"),
                "closes_at": row.get("closing_date"),
                "is_walk_in": row.get("is_walk_in"),
                "walk_in_window": None,
                "hr_emails": [],
                "jd_text": "",
            }

            if row.get("is_walk_in"):
                start, end = row.get("walk_in_start_date"), row.get("closing_date")
                if start or end:
                    job["walk_in_window"] = f"{start or '?'} .. {end or '?'}"

            needs_detail = fetch_details and (
                str(job_id) not in known or str(job_id) in needs_details
            )
            if needs_detail:
                try:
                    listing = _detail(job_id, title)
                    stats["details_fetched"] += 1
                    if listing:
                        job["hr_emails"] = _collect_emails(listing)
                        desc = _text_from_html(listing.get("job_description"))
                        skills = _text_from_html(listing.get("preferred_skills"))
                        job["jd_text"] = (desc + " " + skills).strip()
                        if listing.get("closing_date"):
                            job["closes_at"] = listing["closing_date"]
                        if listing.get("is_walk_in"):
                            job["is_walk_in"] = 1
                            start = listing.get("walk_in_start_date")
                            end = listing.get("walk_in_end_date")
                            if start or end:
                                job["walk_in_window"] = f"{start or '?'} .. {end or '?'}"
                except Exception:
                    stats["errors"] += 1
                http.throttle(0.3)

            if db.upsert_job(con, job):
                stats["new"] += 1

        last_page = payload.get("last_page") or page
        if page >= last_page:
            break
        page += 1
        http.throttle(0.3)

    return stats
