"""Import applications you sent by hand into the database.

The tool only knows about emails it sent itself. Everything sent from the Gmail
web UI or a phone is invisible to it - which is how a company can end up with a
second application within a week of a manual one.

This reads [Gmail]/Sent Mail and creates `sent` rows so the duplicate guard and
the follow-up engine can see your real history.

Only application-shaped mail is imported. Replies, forwards and ordinary
correspondence are left alone.
"""

from __future__ import annotations

import re
from datetime import timezone

from . import db, mailbox

APPLICATION_SUBJECT = re.compile(
    r"(application\s+(for|to)|job\s+vacancy|applying\s+for|resume\s+for|"
    r"application\s*[-–:])",
    re.IGNORECASE,
)

# Subjects we never treat as a job application.
SKIP_SUBJECT = re.compile(r"^(re|fwd|fw)\s*:", re.IGNORECASE)


def _iso(value: str) -> str | None:
    dt = mailbox._as_datetime(value)
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _domain_label(address: str) -> str:
    """`hr@simelabs.com` -> `simelabs`. Skips mail-like subdomains."""
    if "@" not in (address or ""):
        return ""
    domain = address.split("@")[-1].lower().strip(".")
    if not domain:
        return ""
    parts = domain.split(".")
    if len(parts) > 2 and parts[0] in {"mail", "email", "hr", "careers", "jobs", "smtp"}:
        parts = parts[1:]
    return parts[0]


def resolve_company_key(con, address: str) -> str | None:
    """Which known company owns this mailbox?

    Imported rows carry no job_id, so the company has to be recovered from the
    recipient domain. The domain label shares a run of characters with the
    normalised company name often enough to identify it; when it does not, we
    simply record nothing rather than guess.
    """
    label = _domain_label(address)
    if len(label) < 5:
        return None
    for row in con.execute("SELECT company_key FROM companies"):
        key = (row["company_key"] or "").lower()
        if not key:
            continue
        if key[:5] in label or label[:5] in key:
            return row["company_key"]
    return None


def backfill_company_contacts(con, *, write: bool = True) -> int:
    """Repair rows imported before company resolution existed.

    Imported applications have job_id NULL, so a join can never find them. This
    walks them, resolves the company from the recipient domain, and moves
    `companies.last_contacted` forward to the real contact date.
    """
    rows = con.execute(
        """SELECT to_addr, sent_at FROM applications
           WHERE job_id IS NULL AND status = 'sent' AND sent_at IS NOT NULL"""
    ).fetchall()
    fixed = 0
    for row in rows:
        key = resolve_company_key(con, row["to_addr"])
        if not key:
            continue
        fixed += 1
        if write:
            con.execute(
                """
                UPDATE companies
                   SET last_contacted = CASE
                           WHEN last_contacted IS NULL OR last_contacted < ? THEN ?
                           ELSE last_contacted END
                 WHERE company_key = ?
                """,
                (row["sent_at"], row["sent_at"], key),
            )
    if write:
        con.commit()
    return fixed


def import_sent(con, *, days: int = 365, write: bool = True) -> dict:
    messages = mailbox.sent_since(days)
    known = {
        (r["message_id"] or "").strip("<> ")
        for r in con.execute("SELECT message_id FROM applications WHERE message_id IS NOT NULL")
    }

    candidates: list[dict] = []
    skipped_existing = 0
    for msg in messages:
        subject = msg["subject"]
        if not subject or SKIP_SUBJECT.match(subject):
            continue
        if not APPLICATION_SUBJECT.search(subject):
            continue
        message_id = (msg["message_id"] or "").strip("<> ")
        if not message_id or message_id in known:
            skipped_existing += 1
            continue
        recipients = mailbox.addresses_in(msg["to"])
        if not recipients:
            continue
        sent_at = _iso(msg["date"])
        if not sent_at:
            continue
        known.add(message_id)
        candidates.append(
            {
                "to_addr": recipients[0],
                "subject": subject,
                "message_id": message_id,
                "sent_at": sent_at,
            }
        )

    matched = 0
    if write:
        for item in candidates:
            con.execute(
                """
                INSERT INTO applications
                    (job_id, template, resume_variant, to_addr, subject, body,
                     message_id, status, created_at, sent_at, notes)
                VALUES (NULL, NULL, NULL, ?, ?, '', ?, 'sent', ?, ?, ?)
                """,
                (
                    item["to_addr"],
                    item["subject"],
                    item["message_id"],
                    item["sent_at"],
                    item["sent_at"],
                    "imported from Gmail Sent",
                ),
            )
            # The row has no job_id, so the 60-day cooldown cannot find it by
            # joining jobs. Bumping the companies row is what makes imported
            # applications actually block a repeat contact.
            key = resolve_company_key(con, item["to_addr"])
            if not key:
                continue
            matched += 1
            con.execute(
                """
                UPDATE companies
                   SET contact_count = contact_count + 1,
                       last_contacted = CASE
                           WHEN last_contacted IS NULL OR last_contacted < ? THEN ?
                           ELSE last_contacted END
                 WHERE company_key = ?
                """,
                (item["sent_at"], item["sent_at"], key),
            )
        con.commit()

    return {
        "scanned": len(messages),
        "imported": len(candidates),
        "already_known": skipped_existing,
        "companies_matched": matched,
        "rows": candidates,
    }
