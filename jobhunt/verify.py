"""DNS sanity check on the addresses we collected.

A scraped address is worthless if the domain cannot receive mail. This is a
cheap pre-flight that stops us wasting sends on dead domains and taking
bounces (which damage the sending account's reputation).

Uses dnspython when available, then system tools, then a plain A lookup. If DNS
looks entirely broken we refuse to write anything rather than suppress every
address on the machine.
"""

from __future__ import annotations

import socket
import subprocess

from . import db, emails

TOOL_MISSING = "missing"


def _dns_python(domain: str) -> bool | None:
    """True/False from dnspython, None if dnspython is unavailable."""
    try:
        import dns.resolver  # type: ignore
    except ImportError:
        return None
    try:
        if len(dns.resolver.resolve(domain, "MX", lifetime=8)):
            return True
    except Exception:
        pass
    try:
        dns.resolver.resolve(domain, "A", lifetime=8)
        return True
    except Exception:
        return False


def _system(domain: str) -> bool | None:
    for cmd, args in (
        ("dig", ["+short", "MX", domain]),
        ("nslookup", ["-type=MX", domain]),
        ("host", ["-t", "MX", domain]),
    ):
        try:
            proc = subprocess.run(
                [cmd] + args, capture_output=True, text=True, timeout=10
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        out = (proc.stdout or "").strip().lower()
        if not out:
            continue
        if "mail exchanger" in out or "mx" in out or "exchanger" in out:
            return True
    return None


def _socket(domain: str) -> bool:
    try:
        socket.gethostbyname(domain)
        return True
    except OSError:
        return False


def domain_accepts_mail(domain: str) -> bool:
    """True if the domain has an MX, or at least an A record (implicit MX)."""
    if not domain or "." not in domain:
        return False
    result = _dns_python(domain)
    if result is not None:
        return result
    result = _system(domain)
    if result is not None:
        return result
    return _socket(domain)


def verify_all(con, *, dry_run: bool = False) -> dict:
    rows = con.execute(
        "SELECT DISTINCT hr_emails FROM jobs WHERE hr_emails IS NOT NULL AND hr_emails != ''"
    ).fetchall()

    addresses: list[str] = []
    for row in rows:
        addresses.extend(a for a in row["hr_emails"].split(",") if a)

    checked: dict[str, bool] = {}
    dead: list[str] = []
    for addr in sorted(set(addresses)):
        if not emails.is_usable(addr):
            continue
        domain = addr.split("@")[-1]
        if domain not in checked:
            checked[domain] = domain_accepts_mail(domain)
        if not checked[domain]:
            dead.append(addr)

    # Safety valve: if literally every domain failed, DNS is probably down.
    if checked and len(dead) == len(addresses) and len(checked) > 5:
        return {
            "addresses": len(addresses),
            "domains_checked": len(checked),
            "dead_domains": [],
            "dead_addresses": [],
            "suppressed": 0,
            "aborted": "every domain failed lookup - treating as DNS outage, wrote nothing",
        }

    if not dry_run:
        for addr in dead:
            con.execute(
                "INSERT OR IGNORE INTO suppressions (email, reason, created_at) VALUES (?, ?, ?)",
                (addr, "domain has no MX/A record", db.now_iso()),
            )
        con.commit()

    return {
        "addresses": len(addresses),
        "domains_checked": len(checked),
        "dead_domains": sorted({a.split("@")[-1] for a in dead}),
        "dead_addresses": dead,
        "suppressed": 0 if dry_run else len(dead),
        "aborted": None,
    }
