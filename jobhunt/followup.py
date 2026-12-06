"""One polite follow-up per application, and never one that can backfire.

Rules, in order of importance:

  1. Only follow up when the verdict is `silent` or `auto-ack`. A human reply or
     a bounce ends the thread.
  2. At least five business days after the application.
  3. One follow-up per application, ever.
  4. Never follow up if we already contacted that company twice in 60 days.
  5. Thread properly: In-Reply-To/References on the original Message-ID, so it
     appears under the application rather than as a new cold email.
  6. Same daily cap and the same throttling as first-contact mail.
"""

from __future__ import annotations

import random
import re
import smtplib
import time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import make_msgid

from . import compose, db, profile, send
from .credentials import load_credentials

TEMPLATE_PATH = compose.TEMPLATE_DIR / "followup.txt"
MIN_BUSINESS_DAYS = 5
MAX_BUSINESS_DAYS = 21
COMPANY_WINDOW_DAYS = 60

ROLE_FROM_SUBJECT = re.compile(
    r"^(?:application\s+(?:for|to)\s+|job\s+vacancy\s+inquiry\s*[-–:]\s*)",
    re.IGNORECASE,
)
def _signature_tail() -> re.Pattern[str]:
    """Match a trailing "- Your Name" left over from a pasted signature."""
    parts = [p for p in profile.get().name.split() if p]
    if not parts:
        return re.compile(r"(?!x)x")
    return re.compile(r"\s*[-–]\s*" + r"\s+".join(map(re.escape, parts)) + r"\s*$", re.IGNORECASE)


ROLE_TAIL = re.compile(r"\s+(?:position|role|opening|vacancy)\s*$", re.IGNORECASE)


def business_days_between(start: date, end: date) -> int:
    """Whole weekdays between two dates, not counting the start day."""
    if end <= start:
        return 0
    days = 0
    cursor = start
    while cursor < end:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            days += 1
    return days


def _parse_role(subject: str) -> str:
    text = ROLE_FROM_SUBJECT.sub("", subject or "").strip()
    text = _signature_tail().sub("", text)
    text = ROLE_TAIL.sub("", text)
    return text.strip(" -–:") or "the advertised role"


def _company_for(con, row) -> str:
    """Prefer the real company name from jobs, matched by HR address."""
    if row["company"]:
        return row["company"]
    match = con.execute(
        """
        SELECT company FROM jobs
        WHERE hr_emails LIKE '%' || ? || '%'
        ORDER BY score DESC LIMIT 1
        """,
        (row["to_addr"],),
    ).fetchone()
    if match:
        return match["company"]
    domain = row["to_addr"].split("@")[-1]
    stem = domain.split(".")[0]
    return stem.replace("-", " ").title()


def _already_contacted_twice(con, row) -> bool:
    domain = row["to_addr"].split("@")[-1]
    since = (datetime.now() - timedelta(days=COMPANY_WINDOW_DAYS)).isoformat()
    count = con.execute(
        """
        SELECT COUNT(*) n FROM applications
        WHERE id != ? AND to_addr LIKE ? AND sent_at IS NOT NULL AND sent_at >= ?
        """,
        (row["id"], f"%@{domain}", since),
    ).fetchone()["n"]
    return count >= 1


def eligible(con, *, min_days: int = MIN_BUSINESS_DAYS) -> tuple[list, list[tuple]]:
    rows = con.execute(
        """
        SELECT a.*, j.company AS company, j.title AS title
        FROM applications a
        LEFT JOIN jobs j ON j.id = a.job_id
        WHERE a.sent_at IS NOT NULL
          AND a.followup_sent_at IS NULL
          AND a.reply_status IN ('silent', 'auto-ack')
          AND a.status IN ('sent')
        ORDER BY a.sent_at ASC
        """
    ).fetchall()

    picked: list = []
    rejected: list[tuple] = []
    for row in rows:
        sent_at = _date_of(row["sent_at"])
        if not sent_at:
            rejected.append((row["id"], "unreadable sent_at"))
            continue
        waited = business_days_between(sent_at, date.today())
        if waited < min_days:
            rejected.append((row["id"], f"only {waited} business day(s) since sending"))
            continue
        if waited > MAX_BUSINESS_DAYS:
            rejected.append(
                (row["id"], f"{waited} business days old - too late to nudge, reapply instead")
            )
            continue
        suppressed = con.execute(
            "SELECT 1 FROM suppressions WHERE email = ?", (row["to_addr"],)
        ).fetchone()
        if suppressed:
            rejected.append((row["id"], "address is suppressed"))
            continue
        if _already_contacted_twice(con, row):
            rejected.append((row["id"], "company already contacted twice in 60 days"))
            continue
        picked.append(row)
    return picked, rejected


def _date_of(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def render(row, company: str) -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    role = row["title"] or _parse_role(row["subject"] or "")
    applied = _date_of(row["sent_at"])
    body = (
        template.replace("{Job Title}", role)
        .replace("{Company Name}", compose.prose_company(company))
        .replace("{Applied On}", applied.strftime("%d %B %Y") if applied else "recently")
    )
    for placeholder, value in profile.get().placeholders().items():
        body = body.replace(placeholder, value)
    return body


def build_message(address: str, row, company: str) -> EmailMessage:
    sender = profile.get()
    msg = EmailMessage()
    msg["From"] = f"{sender.name} <{address}>"
    msg["To"] = row["to_addr"]
    subject = row["subject"] or "your recent opening"
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    msg["Reply-To"] = address
    msg["Message-ID"] = make_msgid(domain=address.split("@")[-1])

    original_id = (row["message_id"] or "").strip("<> ")
    if original_id:
        msg["In-Reply-To"] = f"<{original_id}>"
        msg["References"] = f"<{original_id}>"

    msg.set_content(render(row, company))

    name = row["resume_variant"] or sender.fallback_resume
    resume = sender.resume_dir / name
    if not resume.exists():
        resume = sender.resume_dir / sender.fallback_resume
    if resume.exists():
        msg.add_attachment(
            resume.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=sender.attachment_name(resume),
        )
    return msg


def followups_today(con) -> int:
    today = date.today().isoformat()
    row = con.execute(
        "SELECT COUNT(*) n FROM applications WHERE substr(followup_sent_at,1,10)=?",
        (today,),
    ).fetchone()
    return row["n"]


def send_batch(
    con,
    *,
    limit: int | None = None,
    go: bool = False,
    ignore_window: bool = False,
    min_days: int = MIN_BUSINESS_DAYS,
    gap: tuple[int, int] = (send.MIN_GAP, send.MAX_GAP),
) -> dict:
    window_ok = send._in_window()
    if not ignore_window and not window_ok and go:
        return {
            "ok": False,
            "reason": "outside send window (Mon-Fri 10:00-17:59 IST)",
            "would_send": 0,
        }

    picked, rejected = eligible(con, min_days=min_days)

    cap = send.daily_cap(con)
    already = send.sent_today(con) + followups_today(con)
    remaining = max(0, cap - already)
    if limit is not None:
        remaining = min(remaining, limit)
    if remaining <= 0:
        return {"ok": False, "reason": f"daily cap reached ({already}/{cap})", "would_send": 0}

    address = password = None
    server = None
    if go:
        address, password = load_credentials()
        server = send._smtp(address, password)

    sent: list[int] = []
    skipped: list[tuple[int, str]] = list(rejected)

    try:
        for row in picked:
            if len(sent) >= remaining:
                break
            if go:
                company = _company_for(con, row)
                send._wait_for_gap(con)
                msg = build_message(address, row, company)
                try:
                    server.send_message(msg)
                except smtplib.SMTPException as exc:
                    skipped.append((row["id"], f"smtp: {exc}"))
                    continue
                con.execute(
                    "UPDATE applications SET followup_sent_at=? WHERE id=?",
                    (db.now_iso(), row["id"]),
                )
                con.commit()
                if len(sent) < remaining - 1:
                    time.sleep(random.randint(*gap))
            sent.append(row["id"])
    finally:
        if server:
            try:
                server.quit()
            except Exception:
                pass

    return {
        "ok": True,
        "mode": "sent" if go else "dry-run",
        "sent": len(sent),
        "ids": sent,
        "skipped": skipped,
        "cap": cap,
        "already_today": already,
    }
