"""Send approved applications, slowly and with hard limits.

Design rules, in order of importance:
  1. Never send anything that is not explicitly approved.
  2. Never exceed a daily cap, and ramp the cap up over the first weeks so a
     Gmail account does not suddenly look like a bulk sender.
  3. Never email the same company twice in 60 days.
  4. Send only during Indian business hours, one at a time, with jitter.

Credentials live in ~/.config/jobhunt/credentials (chmod 600):
    address=you@gmail.com
    app_password=xxxx xxxx xxxx xxxx
"""

from __future__ import annotations

import random
import smtplib
import ssl
import time
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import make_msgid
from zoneinfo import ZoneInfo

from . import db, mailbox, profile
from .compose import attachment_name
from .credentials import load_credentials

IST = ZoneInfo("Asia/Kolkata")

# Week 1 / 2 / 3+ daily caps. Starting at 35 gets filtered.
WARMUP_CAPS = [(7, 12), (14, 22), (999, 35)]
COMPANY_COOLDOWN_DAYS = 60
SEND_WINDOW = (10, 17)  # 10:00-17:59 IST
# Seconds between sends. Wide enough that a 30-message day reads as a person
# working through a list rather than a burst, and still fits the window:
# 30 messages at ~6 minutes average is a bit over three hours.
MIN_GAP, MAX_GAP = 240, 480
# Seconds to wait before each attempt to rebuild a dead SMTP session. Repeated
# timeouts usually mean throttling, and reconnecting instantly makes it worse.
RECONNECT_BACKOFF = (60, 180, 300)


# --------------------------------------------------------------------------
# limits
# --------------------------------------------------------------------------


def _meta_get(con, key: str, default: str | None = None) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _meta_set(con, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    con.commit()


def daily_cap(con) -> int:
    first = _meta_get(con, "first_send_date")
    if not first:
        return WARMUP_CAPS[0][1]
    try:
        started = datetime.strptime(first, "%Y-%m-%d").date()
    except ValueError:
        return WARMUP_CAPS[0][1]
    age = (date.today() - started).days
    for days, cap in WARMUP_CAPS:
        if age < days:
            return cap
    return WARMUP_CAPS[-1][1]


def sent_today(con) -> int:
    today = date.today().isoformat()
    row = con.execute(
        "SELECT COUNT(*) n FROM applications WHERE status='sent' AND substr(sent_at,1,10)=?",
        (today,),
    ).fetchone()
    return row["n"]


def _in_window(now: datetime | None = None) -> bool:
    now = now or datetime.now(IST)
    if now.weekday() >= 5:  # weekend: skip, recruiters don't read then
        return False
    return SEND_WINDOW[0] <= now.hour < SEND_WINDOW[1]


def _company_on_cooldown(con, company_key: str) -> bool:
    row = con.execute(
        "SELECT last_contacted FROM companies WHERE company_key = ?", (company_key,)
    ).fetchone()
    if not row or not row["last_contacted"]:
        return False
    try:
        last = datetime.fromisoformat(row["last_contacted"]).date()
    except ValueError:
        return False
    return (date.today() - last).days < COMPANY_COOLDOWN_DAYS


# --------------------------------------------------------------------------
# building and sending
# --------------------------------------------------------------------------


def build_message(address: str, app_row) -> EmailMessage:
    sender = profile.get()
    msg = EmailMessage()
    msg["From"] = f"{sender.name} <{address}>"
    msg["To"] = app_row["to_addr"]
    msg["Subject"] = app_row["subject"]
    msg["Reply-To"] = address
    msg["Message-ID"] = make_msgid(domain=address.split("@")[-1])
    msg.set_content(app_row["body"])

    name = app_row["resume_variant"] or sender.fallback_resume
    resume = sender.resume_dir / name
    if not resume.exists():
        resume = sender.resume_dir / sender.fallback_resume
    if resume.exists():
        msg.add_attachment(
            resume.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=attachment_name(resume),
        )
    return msg


def _last_send_time(con) -> datetime | None:
    row = con.execute(
        """SELECT MAX(ts) AS ts FROM (
             SELECT sent_at AS ts FROM applications WHERE sent_at IS NOT NULL
             UNION ALL
             SELECT followup_sent_at AS ts FROM applications
             WHERE followup_sent_at IS NOT NULL
           )"""
    ).fetchone()
    if not row or not row["ts"]:
        return None
    try:
        return datetime.fromisoformat(row["ts"])
    except ValueError:
        return None


def _wait_for_gap(con, minimum: int = MIN_GAP) -> None:
    """Honour the gap against the last email actually sent, whoever sent it.

    Two separate runs - or a run plus a follow-up - must not put two emails a
    few seconds apart, which is what happened when a batch ended and the next
    one started immediately.
    """
    last = _last_send_time(con)
    if not last:
        return
    now = datetime.now(last.tzinfo) if last.tzinfo else datetime.now()
    elapsed = (now - last).total_seconds()
    if elapsed < minimum:
        time.sleep(minimum - elapsed)


def _smtp(address: str, password: str) -> smtplib.SMTP:
    context = ssl.create_default_context()
    server = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=45)
    server.login(address, password)
    return server


def send_batch(
    con,
    *,
    limit: int | None = None,
    go: bool = False,
    ignore_window: bool = False,
    dedupe: bool = False,
    cap_override: int | None = None,
    gap: tuple[int, int] = (MIN_GAP, MAX_GAP),
) -> dict:
    """Send approved drafts. `go=False` reports what would happen.

    dedupe=True additionally reads the Gmail Sent folder so an address that was
    emailed by hand (outside this tool) still counts as "already contacted".
    A real send always dedupes; a dry run only does so when asked, because it
    costs an IMAP round trip.
    """
    window_ok = _in_window()
    if not ignore_window and not window_ok and go:
        return {
            "ok": False,
            "reason": "outside send window (Mon-Fri 10:00-17:59 IST)",
            "would_send": 0,
        }

    cap = daily_cap(con)
    if cap_override is not None:
        cap = cap_override
    already = sent_today(con)
    remaining = max(0, cap - already)
    if limit is not None:
        remaining = min(remaining, limit)
    if remaining <= 0:
        return {"ok": False, "reason": f"daily cap reached ({already}/{cap})", "would_send": 0}

    # Hard rule: a real send only ever touches rows you approved. A dry run may
    # preview drafts so you can see what is waiting.
    statuses = ("approved",) if go else ("approved", "draft")
    placeholders = ",".join("?" for _ in statuses)
    rows = con.execute(
        f"""
        SELECT a.*, j.company, j.company_key, j.score
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        WHERE a.status IN ({placeholders})
        ORDER BY j.score DESC, a.id ASC
        """,
        statuses,
    ).fetchall()

    address = password = None
    server = None
    already_emailed: set[str] = set()
    already_domains: set[str] = set()
    if go or dedupe:
        # The database only knows what this tool sent. Your Gmail Sent folder is
        # the real history, and it is where duplicate applications come from.
        try:
            already_emailed = mailbox.recipients_sent_within(COMPANY_COOLDOWN_DAYS)
            already_domains = {a.split("@")[-1] for a in already_emailed}
        except Exception as exc:
            if go:
                return {
                    "ok": False,
                    "reason": f"could not read Sent Mail ({exc}); refusing to send blind",
                    "would_send": 0,
                }
    if go:
        address, password = load_credentials()
        server = _smtp(address, password)

    sent: list[int] = []
    skipped: list[tuple[int, str]] = []
    reconnects = 0
    last_error: Exception | None = None

    try:
        for row in rows:
            if len(sent) >= remaining:
                break

            suppressed = con.execute(
                "SELECT 1 FROM suppressions WHERE email = ?", (row["to_addr"],)
            ).fetchone()
            if suppressed:
                skipped.append((row["id"], "suppressed"))
                continue

            if _company_on_cooldown(con, row["company_key"]):
                skipped.append((row["id"], "company contacted recently"))
                continue

            target = row["to_addr"].lower()
            if target in already_emailed or target.split("@")[-1] in already_domains:
                skipped.append((row["id"], "already emailed in the last 60 days"))
                continue

            if go:
                _wait_for_gap(con, minimum=gap[0])
                msg = build_message(address, row)
                try:
                    if server is None:
                        server = _smtp(address, password)
                    server.send_message(msg)
                except (smtplib.SMTPException, OSError) as exc:
                    # The connection died (idle timeout, throttling, network
                    # blip). Rebuild it so the rest of the batch still goes out -
                    # but do not retry this message: a timeout after DATA may
                    # mean Gmail already accepted it, and a second copy is worse
                    # than a manual check.
                    skipped.append((row["id"], f"smtp: {exc} - not retried"))
                    try:
                        if server is not None:
                            server.quit()
                    except Exception:
                        pass
                    server = None
                    # Back off before reconnecting: hammering a throttling
                    # server just extends the throttle.
                    for delay in RECONNECT_BACKOFF:
                        time.sleep(delay)
                        try:
                            server = _smtp(address, password)
                            reconnects += 1
                            break
                        except Exception as exc2:
                            last_error = exc2
                    if server is None:
                        skipped.append(
                            (row["id"], f"smtp: cannot reconnect: {last_error}")
                        )
                        break
                    continue

                con.execute(
                    "UPDATE applications SET status='sent', sent_at=?, message_id=? WHERE id=?",
                    (db.now_iso(), msg["Message-ID"], row["id"]),
                )
                con.execute(
                    "UPDATE companies SET contact_count = contact_count + 1, "
                    "last_contacted = ? WHERE company_key = ?",
                    (db.now_iso(), row["company_key"]),
                )
                con.execute(
                    "UPDATE jobs SET status='sent' WHERE id=?", (row["job_id"],)
                )
                con.commit()
                if not _meta_get(con, "first_send_date"):
                    _meta_set(con, "first_send_date", date.today().isoformat())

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
        "reconnects": reconnects,
    }


def approve(con, *, ids: list[int] | None = None, all_drafts: bool = False, min_score: float = 0) -> int:
    if ids:
        placeholders = ",".join("?" for _ in ids)
        cur = con.execute(
            f"UPDATE applications SET status='approved' WHERE id IN ({placeholders}) "
            "AND status='draft'",
            ids,
        )
    elif all_drafts:
        cur = con.execute(
            """UPDATE applications SET status='approved'
               WHERE status='draft'
                 AND (job_id IN (SELECT id FROM jobs WHERE score >= ?)
                      OR (? <= 0 AND intent = 'speculative'))""",
            (min_score, min_score),
        )
    else:
        return 0
    con.commit()
    return cur.rowcount
