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
        con.commit()

    return {
        "scanned": len(messages),
        "imported": len(candidates),
        "already_known": skipped_existing,
        "rows": candidates,
    }
