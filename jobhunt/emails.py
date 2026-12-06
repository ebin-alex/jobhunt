"""Email address handling: preference order and sanity filtering."""

from __future__ import annotations

import re

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# Generic mailboxes in the order a recruiter actually reads them.
PREFERENCE = (
    "careers",
    "career",
    "hr",
    "talent",
    "recruit",
    "jobs",
    "job",
    "hiring",
    "people",
    "info",
    "contact",
    "mail",
)

# Never worth emailing.
DENY_DOMAINS = {
    "example.com",
    "sentry.io",
    "wixpress.com",
    "infopark.in",
    "technopark.in",
    "noreply",
    "no-reply",
}

DENY_LOCALPARTS = {"noreply", "no-reply", "donotreply", "postmaster", "abuse", "webmaster"}

# Mailboxes a recruiter actually reads. Used when we are guessing from a page
# rather than being told the address explicitly.
HR_PREFIXES = (
    "careers", "career", "hr", "jobs", "job", "recruitment", "recruit",
    "talent", "hiring", "people", "apply", "resume", "cv", "vacancy", "vacancies",
)


def is_hr_mailbox(addr: str) -> bool:
    local = addr.split("@", 1)[0].lower()
    return any(local == p or local.startswith(p) for p in HR_PREFIXES)


def _rank(addr: str) -> tuple[int, str]:
    local = addr.split("@", 1)[0].lower()
    for i, prefix in enumerate(PREFERENCE):
        if local == prefix:
            return (i, addr)
        if local.startswith(prefix):
            return (i + len(PREFERENCE), addr)
    return (len(PREFERENCE) * 2, addr)


def is_usable(addr: str) -> bool:
    addr = addr.strip().lower().strip(".,;:")
    if not EMAIL_RE.fullmatch(addr):
        return False
    local, _, domain = addr.partition("@")
    if local in DENY_LOCALPARTS:
        return False
    if domain in DENY_DOMAINS:
        return False
    if domain.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
        return False
    return True


def sort_emails(addrs: list[str], *, strict: bool = False) -> list[str]:
    """De-duplicate, drop junk, and put careers@/hr@ first.

    strict=True keeps only HR-looking mailboxes. Use it when the addresses were
    scraped opportunistically off a page (where the first match is often
    marketing@ or a Sentry key), not when a company told us the address.
    """
    seen: list[str] = []
    for addr in addrs:
        addr = (addr or "").strip().lower().strip(".,;:")
        if is_usable(addr) and addr not in seen:
            seen.append(addr)
    if strict:
        seen = [a for a in seen if is_hr_mailbox(a)]
    return sorted(seen, key=_rank)


def best_email(addrs: list[str] | str) -> str | None:
    if isinstance(addrs, str):
        addrs = [a for a in addrs.split(",") if a]
    ranked = sort_emails(addrs)
    return ranked[0] if ranked else None
