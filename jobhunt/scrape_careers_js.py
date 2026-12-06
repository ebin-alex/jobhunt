"""Rendered (JavaScript) version of the pan-India careers scraper.

Most Indian data-centre and hosting companies put their openings behind a
JavaScript front-end or an ATS widget, so plain HTTP returns a shell page with
no job links. This module drives a headless Chromium via Playwright, waits for
the page to settle, then reuses the same extraction rules as scrape_careers.

Falls back to the static scraper automatically if Playwright is not installed.
"""

from __future__ import annotations

import re

from . import db, http
from . import emails as emails_mod
from .scrape_careers import (
    _is_infra_title,
    _job_links,
    _ats_kind,
    _from_ashby,
    _from_greenhouse,
    _from_lever,
    load_registry,
)

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

SETTLE_MS = 2500


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


class Renderer:
    """One browser for the whole run; a new page per URL."""

    def __init__(self) -> None:
        self._pw = None
        self.browser = None
        self.ctx = None

    def __enter__(self) -> "Renderer":
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        self.ctx = self.browser.new_context(
            user_agent=UA,
            locale="en-IN",
            viewport={"width": 1440, "height": 900},
        )
        return self

    def html(self, url: str, *, settle_ms: int = SETTLE_MS) -> str:
        page = self.ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(settle_ms)
            # Nudge lazy-loaded job lists into view.
            try:
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(900)
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(600)
            except Exception:
                pass
            return page.content()
        finally:
            page.close()

    def __exit__(self, *exc) -> None:
        try:
            if self.ctx:
                self.ctx.close()
            if self.browser:
                self.browser.close()
        finally:
            if self._pw:
                self._pw.stop()


def _text_of(html: str) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


APPLY_RE = re.compile(
    r"(view job|apply now|view details|read more|apply for this)", re.IGNORECASE
)
JOB_CODE_RE = re.compile(r"[A-Z]{2,}/\d+/\d{4}")
EXP_RANGE_RE = re.compile(r"^\s*(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*$")
CITY_RE = re.compile(
    r"\b(mumbai|bengaluru|bangalore|hyderabad|chennai|pune|noida|gurugram|gurgaon|"
    r"delhi|kolkata|ahmedabad|kochi|cochin|trivandrum|thiruvananthapuram|kozhikode|"
    r"indore|nashik|jaipur|chandigarh|remote|gandhinagar|visakhapatnam)\b",
    re.IGNORECASE,
)


CAREERS_LINK_RE = re.compile(
    r"(careers?|jobs?|openings|work[- ]with[- ]us|join[- ]us|life[- ]at)", re.IGNORECASE
)


def discover_careers_url(render, domain: str) -> str | None:
    """Find the real careers page from the homepage.

    Guessing paths like /careers is unreliable - half the registry 404s. The
    homepage almost always links to the actual page, whatever it is called.
    """
    from urllib.parse import urljoin

    from bs4 import BeautifulSoup

    for base in (f"https://www.{domain}", f"https://{domain}"):
        try:
            html = render.html(base, settle_ms=1800)
        except Exception:
            continue
        soup = BeautifulSoup(html, "html.parser")
        best = None
        for a in soup.find_all("a", href=True):
            text = " ".join(a.get_text(" ").split())
            href = a["href"]
            if href.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            haystack = f"{text} {href}"
            if CAREERS_LINK_RE.search(haystack):
                # Prefer an explicit careers/jobs path over a generic "join us".
                if re.search(r"(career|job|opening)", href, re.I):
                    return urljoin(base, href)
                best = best or urljoin(base, href)
        if best:
            return best
    return None


def clean_title(raw: str) -> str:
    """Strip location, experience and employment-type text that some ATS tables
    fold into the title cell ('Server Engineer Indore , Raipur 0-1 Full Time')."""
    t = " ".join((raw or "").split())
    t = re.sub(r"\b(?:full|part)[- ]?time\b.*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:contract|permanent|internship)\b.*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\b\d{1,2}\s*(?:-|–|to)\s*\d{1,2}\b.*$", "", t)
    t = re.sub(r"\b\d{1,2}\+?\s*(?:years?|yrs?)\b.*$", "", t, flags=re.IGNORECASE)
    t = CITY_RE.split(t)[0]
    t = re.sub(r"[\s,]+(?:in|at|near|hybrid|remote)$", "", t, flags=re.IGNORECASE)
    return t.strip(" ,-–|") or " ".join((raw or "").split())


def _table_rows(html: str) -> list[dict]:
    """Pull job rows out of table-based ATS pages (tallite, Keka, Darwinbox...).

    These render postings as table cells rather than links, so the anchor-based
    extractor sees nothing. A row counts if it carries a job code or an
    apply/view marker.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    out: list[dict] = []
    for tr in soup.find_all("tr"):
        cells = [" ".join(td.get_text(" ").split()) for td in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if len(cells) < 3:
            continue
        joined = " | ".join(cells)
        if not (APPLY_RE.search(joined) or JOB_CODE_RE.search(joined)):
            continue
        title = clean_title(cells[0])
        if not title or len(title) > 120:
            continue

        experience = next((c for c in cells if EXP_RANGE_RE.match(c)), None)
        location = next((c for c in cells if CITY_RE.search(c) and len(c) < 60), None)
        code_match = JOB_CODE_RE.search(joined)
        link = tr.find("a", href=True)
        out.append(
            {
                "title": title,
                "url": link["href"] if link else None,
                "location": location,
                "experience": experience,
                "code": code_match.group(0) if code_match else None,
                "jd_text": joined,
            }
        )
    return out


def scrape(con, *, only: str | None = None, max_jobs: int = 6) -> dict:
    if not available():
        print("  playwright not installed - falling back to static scraping")
        from .scrape_careers import scrape as static_scrape

        return static_scrape(con, only=only, max_jobs=max_jobs)

    registry = load_registry()
    if only:
        registry = [c for c in registry if only.lower() in c["name"].lower()]

    totals = {"companies": 0, "found": 0, "new": 0, "with_email": 0, "dead": 0}

    with Renderer() as render:
        for company in registry:
            totals["companies"] += 1
            url = None
            html = ""
            for candidate in company.get("urls", []):
                try:
                    rendered = render.html(candidate)
                except Exception:
                    continue
                # A shell page is short; a real careers page has body text.
                if len(_text_of(rendered)) > 400:
                    url, html = candidate, rendered
                    break
            if not url:
                # Last resort: ask the homepage where its careers page lives.
                discovered = discover_careers_url(render, company["domain"])
                if discovered:
                    try:
                        rendered = render.html(discovered)
                        if len(_text_of(rendered)) > 400:
                            url, html = discovered, rendered
                    except Exception:
                        pass
            if not url:
                totals["dead"] += 1
                print(f"  {company['name']:<28} could not render", flush=True)
                continue

            found_emails = emails_mod.sort_emails(
                emails_mod.EMAIL_RE.findall(html), strict=True
            )
            if found_emails:
                totals["with_email"] += 1

            postings: list[dict] = []
            ats = _ats_kind(url)
            if ats:
                kind, slug = ats
                try:
                    if kind == "lever":
                        postings = _from_lever(slug, company["name"])
                    elif kind == "greenhouse":
                        postings = _from_greenhouse(slug, company["name"])
                    elif kind == "ashby":
                        postings = _from_ashby(slug, company["name"])
                except Exception:
                    postings = []
            if not postings:
                table_rows = _table_rows(html)
                if table_rows:
                    postings = table_rows
                else:
                    for title, link in _job_links(html, url)[:max_jobs]:
                        postings.append(
                            {"title": title, "url": link, "jd_text": "", "posted_at": None}
                        )

            totals["found"] += len(postings)
            stored = 0
            for post in postings[:max_jobs]:
                jd = post.get("jd_text") or ""
                if not jd and post.get("url"):
                    try:
                        jd = _text_of(render.html(post["url"], settle_ms=1500))[:6000]
                    except Exception:
                        jd = ""
                if post.get("experience") and "experience" not in jd.lower():
                    jd = f"Experience: {post['experience']} years. {jd}"
                job = {
                    "source": "careers",
                    "source_job_id": post.get("code")
                    or post.get("url")
                    or f"{company['domain']}:{post['title']}",
                    "title": post["title"],
                    "company": company["name"],
                    "domain": company["domain"],
                    "apply_url": post.get("url") or url,
                    "location": post.get("location")
                    or ", ".join(company.get("locations", [])[:3]),
                    "posted_at": post.get("posted_at"),
                    "closes_at": None,
                    "is_walk_in": 0,
                    "walk_in_window": None,
                    "hr_emails": found_emails,
                    "jd_text": jd,
                }
                if db.upsert_job(con, job):
                    stored += 1
            totals["new"] += stored
            print(
                f"  {company['name']:<28} jobs={len(postings):<3} new={stored:<3} "
                f"email={found_emails[0] if found_emails else '-'}",
                flush=True,
            )

    return totals
