"""Read-only IMAP access to the Gmail account we send from.

Used for three things:
  * detecting replies, so we never chase someone who already answered
  * importing applications that were sent by hand (the tool is otherwise blind
    to them, which is how the same company got two emails in one week)
  * a pre-send duplicate check against the real Sent folder

Every fetch uses BODY.PEEK, so running this never marks your mail as read.
"""

from __future__ import annotations

import email
import imaplib
import re
import time
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from typing import Iterator

from .credentials import load_credentials

IMAP_HOST = "imap.gmail.com"
SENT = '"[Gmail]/Sent Mail"'
ALL = '"[Gmail]/All Mail"'

HEADER_FIELDS = "DATE FROM TO CC SUBJECT MESSAGE-ID AUTO-SUBMITTED PRECEDENCE"

# Mailboxes that are not a human replying to us.
NOISE_SENDERS = (
    "mailer-daemon", "postmaster", "mail-daemon", "no-reply", "noreply",
    "donotreply", "do-not-reply",
)

# Automated acknowledgements: "we have received your application".
AUTO_ACK_SUBJECTS = (
    "thank you for applying", "thanks for applying", "application received",
    "we received your application", "your application", "application confirmation",
    "auto-reply", "automatic reply", "out of office", "we have received",
    "successfully applied", "candidate acknowledgement",
)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def connect() -> tuple[imaplib.IMAP4_SSL, str]:
    address, password = load_credentials()
    server = imaplib.IMAP4_SSL(IMAP_HOST, 993)
    server.login(address, password)
    return server, address


def header(msg, key: str) -> str:
    raw = msg.get(key, "") or ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:
        return str(raw).strip()


def imap_date(when: date) -> str:
    """IMAP wants 05-Dec-2026, and only understands English month names."""
    return when.strftime("%d-%b-%Y")


def addresses_in(value: str) -> list[str]:
    return [a.lower() for a in EMAIL_RE.findall(value or "")]


def iter_headers(
    server: imaplib.IMAP4_SSL,
    mailbox: str,
    criteria: str = "ALL",
    throttle: float = 0.0,
) -> Iterator[dict]:
    """Yield header dicts for messages matching `criteria`, newest first."""
    typ, _ = server.select(mailbox, readonly=True)
    if typ != "OK":
        return
    typ, data = server.search(None, criteria)
    if typ != "OK":
        return
    ids = data[0].split()
    for num in reversed(ids):
        typ, fetched = server.fetch(num, f"(BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
            continue
        msg = email.message_from_bytes(fetched[0][1])
        if throttle:
            time.sleep(throttle)
        yield {
            "uid": num,
            "date": header(msg, "Date"),
            "from": header(msg, "From"),
            "to": header(msg, "To"),
            "cc": header(msg, "Cc"),
            "subject": header(msg, "Subject"),
            "message_id": header(msg, "Message-ID").strip("<> "),
            "auto_submitted": header(msg, "Auto-Submitted"),
            "precedence": header(msg, "Precedence"),
        }


def collect(
    mailbox_name: str,
    criteria: str = "ALL",
    *,
    attempts: int = 4,
    throttle: float = 0.05,
) -> list[dict]:
    """Fetch headers with a fresh connection per attempt.

    Gmail drops long IMAP sessions, and it throttles harder right after a batch
    of sends. A dropped socket is not an error worth surfacing - reconnect and
    carry on, backing off a little each time.
    """
    last: Exception | None = None
    for attempt in range(attempts):
        server = None
        try:
            server, _ = connect()
            return list(iter_headers(server, mailbox_name, criteria, throttle))
        except (imaplib.IMAP4.abort, OSError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
        finally:
            if server is not None:
                try:
                    server.logout()
                except Exception:
                    pass
    raise RuntimeError(f"IMAP unavailable after {attempts} attempts: {last}")


def sent_since(days: int = 60) -> list[dict]:
    """Header dicts for everything we sent in the last `days` days."""
    since = date.today() - timedelta(days=days)
    return collect(SENT, f"(SINCE {imap_date(since)})")


def recipients_sent_within(days: int = 60) -> set[str]:
    """Every address we have already emailed in the window."""
    out: set[str] = set()
    for msg in sent_since(days):
        out.update(addresses_in(msg["to"]))
        out.update(addresses_in(msg["cc"]))
    return out


def _is_noise(sender: str) -> bool:
    low = sender.lower()
    return any(n in low for n in NOISE_SENDERS)


def is_auto_ack(subject: str, auto_submitted: str = "", precedence: str = "") -> bool:
    if auto_submitted and auto_submitted.lower() not in ("no", ""):
        return True
    if precedence.lower() in ("bulk", "auto_reply", "junk"):
        return True
    low = (subject or "").lower()
    return any(s in low for s in AUTO_ACK_SUBJECTS)


def classify(app_row, messages: list[dict], own_address: str) -> tuple[str, str]:
    """Return (verdict, evidence) for one application.

    verdict is one of: replied | auto-ack | bounced | silent
    """
    domain = app_row["to_addr"].split("@")[-1].lower()
    sent_at = _as_datetime(app_row["sent_at"])
    our_msg_id = (app_row["message_id"] or "").strip("<> ")

    inbound: list[dict] = []
    for msg in messages:
        sender_addrs = addresses_in(msg["from"])
        if not sender_addrs:
            continue
        if own_address.lower() in sender_addrs:
            continue
        received = _as_datetime(msg["date"])
        if sent_at and received and _before(received, sent_at):
            continue
        if any(a.split("@")[-1] == domain for a in sender_addrs):
            inbound.append(msg)
        elif _is_noise(msg["from"]) and our_msg_id and our_msg_id in (
            msg.get("subject", "") + msg.get("from", "")
        ):
            inbound.append(msg)

    if not inbound:
        return "silent", ""

    for msg in inbound:
        if _is_noise(msg["from"]):
            return "bounced", f"bounce from {msg['from']} on {msg['date']}"

    real = [m for m in inbound if not is_auto_ack(m["subject"], m.get("auto_submitted", ""), m.get("precedence", ""))]
    if real:
        m = real[0]
        return "replied", f"{m['from']} on {m['date']}: {m['subject']}"

    m = inbound[0]
    return "auto-ack", f"{m['from']} on {m['date']}: {m['subject']}"


def _as_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None


def _before(a: datetime, b: datetime) -> bool:
    """True when a is earlier than b, tolerating naive vs aware datetimes."""
    if a.tzinfo is None and b.tzinfo is not None:
        a = a.replace(tzinfo=b.tzinfo)
    elif b.tzinfo is None and a.tzinfo is not None:
        b = b.replace(tzinfo=a.tzinfo)
    return a < b
