"""Read job-alert emails and turn them into a dated, ranked digest.

Naukri's alerts carry no HR addresses - applying happens inside their portal -
so this lane produces links, not recipients. It answers one question without
opening the site: what is new this week, and is any of it worth 30 seconds?

The alert markup is stable enough to parse directly:

    .job-card > a.job-title-link[href]
        /jd/job-listings-<title>-<company>-<location...>-<n>-to-<m>-years-<DDMMYY>

Three things fall out of that URL for free: the experience band, the locations,
and the posting date (the trailing code starts with DDMMYY). No extra requests,
no scraping of naukri.com itself - this only ever reads mail you already have.
"""

from __future__ import annotations

import email
import imaplib
import re
import time
from datetime import date, timedelta
from email.utils import parseaddr

from bs4 import BeautifulSoup

from . import mailbox

ALERT_SENDERS = ("naukrialerts@naukri.com",)

# ...-<lo>-to-<hi>-years-<DDMMYY>
URL_WITH_EXP = re.compile(
    r"/jd/job-listings-(?P<slug>.+?)-(?P<lo>\d{1,2})-to-(?P<hi>\d{1,2})-years-(?P<code>\d{6})"
)
# ...-<DDMMYY>  (postings that publish no experience band)
URL_NO_EXP = re.compile(r"/jd/job-listings-(?P<slug>.+?)-(?P<code>\d{6})(?:\?|$)")

# Location fragments that appear at the end of the slug. Used to peel the
# location off so what remains is the company.
LOCATION_TOKENS = {
    "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "chennai", "kochi",
    "cochin", "trivandrum", "thiruvananthapuram", "kozhikode", "calicut",
    "mysuru", "mysore", "noida", "gurugram", "gurgaon", "delhi", "new-delhi",
    "ahmedabad", "kolkata", "jaipur", "indore", "coimbatore", "remote", "hybrid",
    "all-areas", "india", "ncr", "navi-mumbai", "thane", "vadodara",
    "bhubaneswar", "chandigarh", "lucknow", "nagpur", "trichy",
    "tiruchirappalli", "visakhapatnam", "madurai", "mangaluru", "mangalore",
    "thrissur", "kollam", "kannur", "kottayam", "ernakulam", "aluva",
    "palakkad", "tirupati", "vijayawada", "warangal", "gandhinagar", "surat",
}

# Name fragments that should not be title-cased into "It" or "Mnc".
ACRONYMS = {
    "it": "IT", "mnc": "MNC", "hcl": "HCL", "tcs": "TCS", "ibm": "IBM",
    "aws": "AWS", "hpe": "HPE", "erp": "ERP", "l1": "L1", "l2": "L2",
}

CTC_RE = re.compile(r"(\d[\d.,]*\s*-\s*\d[\d.,]*\s*lacs?\s*p\.?a\.?)", re.IGNORECASE)


def fix_title(title: str) -> str:
    """Naukri title-cases 'IT' into 'It'; put the acronym back."""
    text = " ".join((title or "").split())
    return re.sub(r"\bIt\b", "IT", text) if re.match(r"^It\b", text) else text


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def posted_on(code: str) -> date | None:
    """The trailing code starts with DDMMYY, e.g. 041226 -> 4 Dec 2026."""
    if not code or len(code) < 6:
        return None
    day, month, year = code[0:2], code[2:4], code[4:6]
    try:
        return date(2000 + int(year), int(month), int(day))
    except ValueError:
        return None


def company_from_slug(title: str, slug: str) -> str:
    """Peel the title and the trailing locations off the slug."""
    title_slug = _slug(title)
    rest = slug
    if title_slug and rest.startswith(title_slug):
        rest = rest[len(title_slug) :].strip("-")

    parts = rest.split("-") if rest else []
    while parts and "-".join(parts[-2:]) in LOCATION_TOKENS:
        parts = parts[:-2]
    while parts and parts[-1] in LOCATION_TOKENS:
        parts = parts[:-1]

    words = []
    for word in parts:
        words.append(ACRONYMS.get(word, word.capitalize()))
    return " ".join(words)


def locations_from_slug(title: str, slug: str) -> str:
    """Whatever location fragments survive after the company is removed."""
    title_slug = _slug(title)
    rest = slug
    if title_slug and rest.startswith(title_slug):
        rest = rest[len(title_slug) :].strip("-")
    # Drop the trailing location run, then whatever is left at the tail is the
    # company; the location is everything after it.
    parts = rest.split("-") if rest else []
    tail: list[str] = []
    while parts:
        pair = "-".join(parts[-2:])
        if pair in LOCATION_TOKENS:
            tail[:0] = [pair]
            parts = parts[:-2]
        elif parts[-1] in LOCATION_TOKENS:
            tail[:0] = [parts[-1]]
            parts = parts[:-1]
        else:
            break
    return ", ".join(t.replace("-", " ").title() for t in tail)


def _card_text(card) -> str:
    return re.sub(r"\s+", " ", card.get_text(" ", strip=True))


def parse_naukri_alert(html: str) -> list[dict]:
    """Extract postings from one Naukri alert email body."""
    soup = BeautifulSoup(html or "", "html.parser")
    found: list[dict] = []

    for card in soup.select(".job-card"):
        link = card.select_one("a.job-title-link")
        if link is None:
            continue
        href = link.get("href", "") or ""
        title_el = card.select_one(".job-title-text")
        title = title_el.get_text(" ", strip=True) if title_el else link.get_text(" ", strip=True)
        if not title:
            continue

        m = URL_WITH_EXP.search(href)
        exp_lo = exp_hi = None
        if m:
            slug, code = m.group("slug"), m.group("code")
            exp_lo, exp_hi = int(m.group("lo")), int(m.group("hi"))
        else:
            m = URL_NO_EXP.search(href)
            if not m:
                continue
            slug, code = m.group("slug"), m.group("code")

        text = _card_text(card)
        ctc_match = CTC_RE.search(text)
        ctc = ctc_match.group(1) if ctc_match else (
            "Not disclosed" if "not disclosed" in text.lower() else ""
        )

        found.append(
            {
                "title": fix_title(title),
                "company": company_from_slug(title, slug),
                "location": locations_from_slug(title, slug),
                "exp_lo": exp_lo,
                "exp_hi": exp_hi,
                "posted": posted_on(code),
                "ctc": ctc,
                "url": href if href.startswith("http") else "https://www.naukri.com" + href,
                "source": "naukri-alert",
            }
        )
    return found


def _body_of(msg: email.message.Message) -> str:
    html_part = text_part = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "text/html" and not html_part:
            html_part = part.get_payload(decode=True).decode("utf-8", "ignore")
        elif ctype == "text/plain" and not text_part:
            text_part = part.get_payload(decode=True).decode("utf-8", "ignore")
    return html_part or text_part


def fetch_alert_bodies(days: int = 21, attempts: int = 3) -> list[tuple[str, str]]:
    """Full bodies of recent alert emails, newest first. Reconnects on abort."""
    since = date.today() - timedelta(days=days)
    criteria = (
        '(FROM "naukrialerts@naukri.com" SINCE %s)' % mailbox.imap_date(since)
    )
    last: Exception | None = None
    for attempt in range(attempts):
        server = None
        try:
            server, _ = mailbox.connect()
            server.select("INBOX", readonly=True)
            typ, data = server.search(None, criteria)
            if typ != "OK":
                return []
            out: list[tuple[str, str]] = []
            for num in reversed(data[0].split()):
                typ, fetched = server.fetch(num, "(BODY.PEEK[])")
                if typ != "OK" or not fetched or not isinstance(fetched[0], tuple):
                    continue
                msg = email.message_from_bytes(fetched[0][1])
                sender = parseaddr(msg.get("From", ""))[1].lower()
                if not any(s in sender for s in ALERT_SENDERS):
                    continue
                out.append((msg.get("Subject", ""), _body_of(msg)))
                time.sleep(0.05)
            return out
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


def collect(days: int = 21) -> list[dict]:
    """Every posting across recent alert emails, de-duplicated by URL."""
    seen: dict[str, dict] = {}
    for _subject, body in fetch_alert_bodies(days):
        for job in parse_naukri_alert(body):
            seen.setdefault(job["url"], job)
    return list(seen.values())
