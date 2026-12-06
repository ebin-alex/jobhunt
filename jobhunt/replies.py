"""Work out what happened to each application we sent.

For every application with a `sent_at`, look in All Mail for anything arriving
from that company's domain afterwards, then label it:

    replied    a human wrote back
    auto-ack   "thank you for applying" machinery
    bounced    delivery failure
    silent     nothing at all

This runs before any follow-up. Chasing someone who already replied is the one
mistake that makes an automated job hunt look automated, so the follow-up engine
refuses to act unless the verdict is `silent`.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import db, mailbox
from .credentials import load_credentials

LOOKBACK_DAYS = 120


def _oldest(rows) -> date:
    dates = []
    for row in rows:
        dt = mailbox._as_datetime(row["sent_at"])
        if dt:
            dates.append(dt.date())
    if not dates:
        return date.today() - timedelta(days=LOOKBACK_DAYS)
    return min(dates) - timedelta(days=1)


def scan(con, *, write: bool = True) -> dict:
    rows = con.execute(
        """
        SELECT id, to_addr, subject, message_id, sent_at, status, reply_status
        FROM applications
        WHERE sent_at IS NOT NULL
          AND status IN ('sent', 'replied', 'bounced')
        ORDER BY sent_at DESC
        """
    ).fetchall()
    if not rows:
        return {"checked": 0, "replied": 0, "auto-ack": 0, "bounced": 0, "silent": 0, "changes": []}

    own_address, _ = load_credentials()
    since = _oldest(rows)

    messages = mailbox.collect(mailbox.ALL, f"(SINCE {mailbox.imap_date(since)})")

    tally = {"checked": 0, "replied": 0, "auto-ack": 0, "bounced": 0, "silent": 0}
    changes: list[tuple[int, str, str, str]] = []

    for row in rows:
        verdict, evidence = mailbox.classify(row, messages, own_address)
        tally["checked"] += 1
        tally[verdict] += 1

        # Never lose a confirmed reply to a later empty scan.
        if row["reply_status"] == "replied" and verdict in ("silent", "auto-ack"):
            continue
        if row["reply_status"] != verdict:
            changes.append((row["id"], row["to_addr"], row["reply_status"] or "-", verdict))

        if not write:
            continue

        status = row["status"]
        if verdict == "replied":
            status = "replied"
        elif verdict == "bounced":
            status = "bounced"
            con.execute(
                "INSERT OR IGNORE INTO suppressions (email, reason, created_at) VALUES (?, ?, ?)",
                (row["to_addr"], f"hard bounce: {evidence[:120]}", db.now_iso()),
            )
        con.execute(
            """UPDATE applications
               SET status = ?, reply_status = ?, reply_evidence = ?, reply_checked_at = ?
               WHERE id = ?""",
            (status, verdict, evidence[:400], db.now_iso(), row["id"]),
        )

    if write:
        con.commit()

    return {**tally, "changes": changes}
