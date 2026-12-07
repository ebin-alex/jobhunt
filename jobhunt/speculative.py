"""Speculative applications: email companies that run infrastructure but are not
advertising a matching role.

The Kerala boards are exhausted - about 26 companies ever scored as relevant and
23 have been contacted - so waiting for a perfect posting means the email lane
sits idle. This module flips the question: instead of "which posting matches my
profile", it asks "which reachable companies actually run Linux infrastructure".

A company qualifies when it publishes an HR address, none of its current
postings match the profile, and its job descriptions mention real
infrastructure (linux/aws/docker/datacenter...). Those are the companies worth a
short, honest speculative email.

Every guard still applies: the 60-day company cooldown, the exclude list, the
daily cap, and one email per company.
"""

from __future__ import annotations

import re

from . import compose, db, emails, profile, send

TEMPLATE = "speculative.txt"

# "Simelabs - An Astek Company" -> "Simelabs". The trailing descriptor is a
# marketing tagline, not part of the trading name.
DESCRIPTOR = re.compile(r"\s[-–—]\s")

# Words that mean "this company runs real infrastructure", as opposed to a
# company that merely posts a lot of developer roles.
INFRA_KEYWORDS = (
    "linux", "ubuntu", "rhel", "centos", "debian", "aws", "azure", "gcp",
    "server", "datacenter", "data center", "devops", "sysadmin",
    "infrastructure", "vmware", "kubernetes", "docker", "nginx", "apache",
    "dns", "ipmi", "idrac", "ilo", "proxmox", "zabbix", "nagios",
    "monitoring", "noc", "cloud", "hosting", "backup", "firewall", "tcp/ip",
    "vlan", "storage", "networking", "virtualization", "hypervisor",
)


def display_name(company: str) -> str:
    """Trading name only: no tagline, no parenthetical descriptor, no suffix."""
    short = DESCRIPTOR.split(company or "")[0]
    short = short.split("(")[0]
    return compose.prose_company(short).strip(" -–,.")


def _infra_hits(con, company_key: str) -> list[str]:
    rows = con.execute(
        "SELECT title, jd_text FROM jobs WHERE company_key = ?", (company_key,)
    ).fetchall()
    blob = " ".join(
        ((r["title"] or "") + " " + (r["jd_text"] or "")).lower() for r in rows
    )
    return sorted({k for k in INFRA_KEYWORDS if k in blob})


def plausible_address(company_key: str, address: str) -> bool:
    """Does the mailbox plausibly belong to this company?

    Board postings sometimes carry an address copy-pasted from somewhere else -
    a foreign parent, a sister brand, a supplier. A speculative email to the
    wrong company is worse than no email, so require the domain to share a
    meaningful run of characters with the company name.
    """
    domain = (address or "").split("@")[-1].lower()
    label = domain.split(".")[0] if domain else ""
    if len(label) < 5:
        return False
    return company_key[:5] in label or label[:5] in company_key


def candidates(
    con,
    *,
    min_infra: int = 3,
    limit: int | None = None,
    include_contacted: bool = False,
) -> list[dict]:
    """Companies worth a speculative email, strongest infrastructure first."""
    exclusions = compose.load_exclusions()

    contacted = {
        r["company_key"]
        for r in con.execute(
            """SELECT DISTINCT j.company_key FROM jobs j
               JOIN applications a ON a.job_id = j.id
               WHERE a.status = 'sent' AND a.sent_at > datetime('now', '-60 days')"""
        )
        if r["company_key"]
    }
    # The companies table is the other record of contact (set at send time).
    for r in con.execute(
        "SELECT company_key, last_contacted FROM companies WHERE last_contacted IS NOT NULL"
    ):
        try:
            from datetime import date, datetime

            last = datetime.fromisoformat(r["last_contacted"]).date()
            if (date.today() - last).days < send.COMPANY_COOLDOWN_DAYS:
                contacted.add(r["company_key"])
        except ValueError:
            continue

    rows = con.execute(
        """
        SELECT company_key, MAX(company) AS name, MAX(hr_emails) AS emails,
               COUNT(*) AS jobs, MAX(score) AS best
        FROM jobs
        WHERE hr_emails != '' AND company_key != ''
        GROUP BY company_key
        HAVING MAX(score) < 45
        ORDER BY COUNT(*) DESC
        """
    ).fetchall()

    out: list[dict] = []
    for row in rows:
        if not include_contacted and row["company_key"] in contacted:
            continue
        if compose.is_excluded(row["name"], exclusions):
            continue

        hits = _infra_hits(con, row["company_key"])
        if len(hits) < min_infra:
            continue

        address = None
        addrs = [a for a in (row["emails"] or "").split(",") if a]
        # Speculative mail goes to a published careers@/hr@ mailbox only. Never
        # cold-email a named individual who happens to appear in a posting.
        ranked = emails.sort_emails(addrs, strict=True)
        ranked = [a for a in ranked if plausible_address(row["company_key"], a)]
        if ranked:
            address = ranked[0]
        if not address:
            continue

        # Anchor the application to this company's best-scoring posting. That
        # keeps the send-time joins and the company cooldown working, while
        # intent='speculative' records that it is not a response to that role.
        anchor = con.execute(
            """SELECT id, title FROM jobs WHERE company_key = ?
               ORDER BY score DESC, id ASC LIMIT 1""",
            (row["company_key"],),
        ).fetchone()
        if anchor is None:
            continue

        out.append(
            {
                "company": row["name"],
                "display": display_name(row["name"]),
                "company_key": row["company_key"],
                "job_id": anchor["id"],
                "anchor_title": anchor["title"],
                "email": address,
                "jobs": row["jobs"],
                "best_score": row["best"],
                "infra": hits,
            }
        )

    out.sort(key=lambda c: (-len(c["infra"]), -c["jobs"]))
    return out[:limit] if limit else out


def _subject() -> str:
    prof = profile.get()
    return f"Application for {prof.headline or 'Linux Systems Administrator'} - {prof.name}"


def compose_candidate(con, cand: dict, *, dry_run: bool = True) -> dict:
    """Write one speculative draft. Returns a small result dict."""
    existing = con.execute(
        """SELECT id FROM applications
           WHERE to_addr = ? AND status != 'skipped'
             AND created_at > datetime('now', '-60 days')""",
        (cand["email"],),
    ).fetchone()
    if existing:
        return {"company": cand["company"], "status": "skipped", "reason": "already composed"}

    subject = _subject()
    body = compose.render_body(TEMPLATE, "", cand.get("display") or cand["company"], "")
    attachment = compose.resume_path("linux-admin")

    eml_path = None
    if dry_run:
        compose.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        path = compose.QUEUE_DIR / f"spec-{compose._safe_name(cand['company'])}.eml"
        msg = compose.build_eml(cand["email"], subject, body, attachment)
        path.write_bytes(bytes(msg))
        eml_path = str(path)

    con.execute(
        """
        INSERT INTO applications
            (job_id, template, resume_variant, to_addr, subject, body, status,
             intent, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'draft', 'speculative', ?)
        """,
        (cand["job_id"], TEMPLATE, attachment.name, cand["email"], subject, body, db.now_iso()),
    )
    con.commit()
    return {
        "company": cand["company"],
        "status": "drafted",
        "to": cand["email"],
        "infra": len(cand["infra"]),
        "eml": eml_path,
    }


def compose_batch(con, *, min_infra: int = 3, limit: int = 30, dry_run: bool = True) -> list[dict]:
    picked = candidates(con, min_infra=min_infra, limit=limit)
    return [compose_candidate(con, cand, dry_run=dry_run) for cand in picked]
