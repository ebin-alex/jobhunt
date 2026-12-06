"""Pan-India company careers-page poller.

Big Indian IT services firms only accept applications through their portals, so
there is no email lane there. But data-centre, hosting and MSP companies publish
careers@ / recruitment@ addresses on their own careers pages - and those are the
companies that actually hire a 1-year Linux administrator.

Strategy per company:
  1. try its candidate careers URLs until one returns real content
  2. if it uses a known ATS (Greenhouse / Lever / Ashby), read the public JSON
  3. otherwise scrape job links off the HTML page
  4. keep only infrastructure-relevant roles, and pull careers@ off the page
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from . import db, http
from . import emails as emails_mod

BASE_DIR = Path(__file__).resolve().parent.parent
REGISTRY = BASE_DIR / "jobhunt" / "companies.json"

# A role must contain one of these to be worth storing.
INFRA_KEYWORDS = (
    "linux", "system admin", "system engineer", "sysadmin", "server", "unix",
    "cloud", "devops", "sre", "site reliability", "infrastructure", "platform",
    "noc", "network", "datacenter", "data center", "technical support",
    "application support", "it support", "support engineer", "hosting",
    "monitoring", "operations engineer", "virtualization", "vmware",
)

JOBISH_HREF = re.compile(
    r"(/jobs?/|/jobs?$|/opening|/position|/vacanc|/apply"
    r"|/careers?/[a-z0-9][a-z0-9._-]{2,}"
    r"|jobid=|gh_jid=|lever\.co|greenhouse\.io|ashbyhq\.com|/o/[a-z0-9-]{3,})",
    re.IGNORECASE,
)


def load_registry() -> list[dict]:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def _is_infra_title(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in INFRA_KEYWORDS)


# --------------------------------------------------------------------------
# ATS handlers
# --------------------------------------------------------------------------


def _ats_kind(url: str) -> tuple[str, str] | None:
    host = urlparse(url).netloc.lower()
    m = re.search(r"jobs\.lever\.co/([^/?#]+)", url, re.I)
    if m:
        return "lever", m.group(1)
    m = re.search(r"boards\.greenhouse\.io/([^/?#]+)", url, re.I)
    if m:
        return "greenhouse", m.group(1)
    m = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)", url, re.I)
    if m:
        return "ashby", m.group(1)
    if "greenhouse.io" in host:
        return "greenhouse", ""
    return None


def _from_lever(org: str, company: str) -> list[dict]:
    resp = http.get(f"https://api.lever.co/v0/postings/{org}?mode=json")
    if resp.status_code != 200:
        return []
    out = []
    for post in resp.json():
        title = post.get("text") or ""
        if not _is_infra_title(title):
            continue
        out.append(
            {
                "title": title,
                "url": post.get("hostedUrl"),
                "jd_text": (post.get("descriptionPlain") or "")[:6000],
                "posted_at": None,
            }
        )
    return out


def _from_greenhouse(board: str, company: str) -> list[dict]:
    resp = http.get(
        f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    )
    if resp.status_code != 200:
        return []
    out = []
    for job in resp.json().get("jobs", []):
        title = job.get("title") or ""
        if not _is_infra_title(title):
            continue
        jd = re.sub(r"<[^>]+>", " ", job.get("content") or "")
        out.append(
            {
                "title": title,
                "url": job.get("absolute_url"),
                "jd_text": re.sub(r"\s+", " ", jd)[:6000],
                "posted_at": (job.get("updated_at") or "")[:10] or None,
            }
        )
    return out


def _from_ashby(org: str, company: str) -> list[dict]:
    resp = http.get(
        f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=false"
    )
    if resp.status_code != 200:
        return []
    out = []
    for job in resp.json().get("jobs", []):
        title = job.get("title") or ""
        if not _is_infra_title(title):
            continue
        jd = re.sub(r"<[^>]+>", " ", job.get("descriptionHtml") or "")
        out.append(
            {
                "title": title,
                "url": job.get("jobUrl"),
                "jd_text": re.sub(r"\s+", " ", jd)[:6000],
                "posted_at": None,
            }
        )
    return out


# --------------------------------------------------------------------------
# plain HTML careers pages
# --------------------------------------------------------------------------


def _job_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Extract candidate job-posting links.

    The href must look like a posting, not just the anchor text. Without this
    check, a careers page's own navigation ("VPS Hosting", "Data Center in
    Noida") gets stored as a job - which is exactly what happened on the first
    pass over this registry.
    """
    soup = BeautifulSoup(html, "html.parser")
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        text = " ".join(a.get_text(" ").split())
        href = a["href"]
        if not text or len(text) > 90 or len(text) < 4:
            continue
        if not _is_infra_title(text):
            continue
        if not JOBISH_HREF.search(href):
            continue
        absolute = urljoin(base_url, href)
        if absolute in seen or absolute.startswith(("mailto:", "tel:", "javascript:")):
            continue
        if absolute.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(absolute)
        found.append((text, absolute))
    return found


def _page_text(url: str) -> str:
    resp = http.get(url)
    if resp.status_code != 200:
        return ""
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()[:6000]


def _first_live_url(company: dict) -> tuple[str, str] | None:
    for url in company.get("urls", []):
        try:
            resp = http.get(url, timeout=12)
        except Exception:
            continue
        if resp.status_code == 200 and len(resp.text) > 1500:
            return url, resp.text
    return None


def scrape_company(con, company: dict, *, max_jobs: int = 8) -> dict:
    stats = {"name": company["name"], "found": 0, "stored": 0, "email": None, "error": None}

    live = _first_live_url(company)
    if not live:
        stats["error"] = "no live careers url"
        return stats

    url, html = live
    found_emails = emails_mod.sort_emails(emails_mod.EMAIL_RE.findall(html), strict=True)
    if found_emails:
        stats["email"] = found_emails[0]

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
        except Exception as exc:
            stats["error"] = f"ats {kind}: {exc}"
    else:
        links = _job_links(html, url)
        # Deduplicate by href, cap the detail fetches we do per company.
        for title, link in links[:max_jobs]:
            postings.append({"title": title, "url": link, "jd_text": "", "posted_at": None})

    stats["found"] = len(postings)

    for post in postings[:max_jobs]:
        jd = post.get("jd_text") or ""
        if not jd and post.get("url"):
            try:
                jd = _page_text(post["url"])
            except Exception:
                jd = ""
            http.throttle(0.3)

        job = {
            "source": "careers",
            "source_job_id": post.get("url") or f"{company['domain']}:{post['title']}",
            "title": post["title"],
            "company": company["name"],
            "domain": company["domain"],
            "apply_url": post.get("url"),
            "location": ", ".join(company.get("locations", [])[:3]),
            "posted_at": post.get("posted_at"),
            "closes_at": None,
            "is_walk_in": 0,
            "walk_in_window": None,
            "hr_emails": found_emails,
            "jd_text": jd,
        }
        if db.upsert_job(con, job):
            stats["stored"] += 1

    return stats


def scrape(con, *, only: str | None = None, max_jobs: int = 8) -> dict:
    registry = load_registry()
    if only:
        registry = [c for c in registry if only.lower() in c["name"].lower()]

    totals = {"companies": 0, "found": 0, "new": 0, "with_email": 0, "dead": 0}
    for company in registry:
        try:
            stats = scrape_company(con, company, max_jobs=max_jobs)
        except Exception as exc:
            stats = {"name": company["name"], "found": 0, "stored": 0, "error": str(exc), "email": None}
        totals["companies"] += 1
        totals["found"] += stats.get("found", 0)
        totals["new"] += stats.get("stored", 0)
        if stats.get("email"):
            totals["with_email"] += 1
        if stats.get("error"):
            totals["dead"] += 1
            print(f"  {company['name']:<28} {stats['error']}", flush=True)
        else:
            print(
                f"  {company['name']:<28} jobs={stats.get('found', 0):<3} "
                f"new={stats.get('stored', 0):<3} email={stats.get('email') or '-'}",
                flush=True,
            )
        http.throttle(0.4)

    return totals
