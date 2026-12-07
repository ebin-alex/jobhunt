"""Turn pasted job-post text into jobs the normal pipeline can use.

Recruiters post vacancies on LinkedIn and similar feeds with an address in the
post itself - "share your resume with hr@acme.com". Those addresses are
published for exactly this purpose, so they are safe to apply to, unlike
guessed name patterns.

Nothing here touches the network. You copy the post text (or a file of many)
and this extracts the role, the company and the mailbox, then stores them as
ordinary jobs. From that point the usual flow applies: `queue` scores them,
`compose` writes the draft, you approve, `send` sends.
"""

from __future__ import annotations

import hashlib
import re

from . import db, emails, match

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# "Role: NOC Engineer", "Job Title - Linux Admin", "Position: ..."
TITLE_FIELD = re.compile(
    r"(?:job\s*title|position|role|designation|post)\s*[:\-–]\s*([^\n|]{3,70})",
    re.IGNORECASE,
)
# "Hiring for NOC Engineer", "looking for a Linux Administrator"
TITLE_PHRASE = re.compile(
    r"(?:hiring|looking\s+for|urgent\s+(?:requirement|opening)|vacanc(?:y|ies)|"
    r"opening|requirement)s?\s*(?:for|of|:)?\s*(?:an?\s+|the\s+)?([^\n|.]{3,70})",
    re.IGNORECASE,
)
COMPANY_FIELD = re.compile(
    r"(?:company|organisation|organization|employer)\s*[:\-–]\s*([^\n|]{2,50})",
    re.IGNORECASE,
)
COMPANY_AT = re.compile(r"\b(?:at|with)\s+([A-Z][\w&.'\-]*(?:\s+[A-Z][\w&.'\-]*){0,4})")
EXPERIENCE = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:\+)?\s*(?:years?|yrs?)", re.I)

# Bytes that usually separate one pasted post from the next.
SEPARATOR = re.compile(r"^\s*(?:-{3,}|={3,}|\*{3,})\s*$", re.MULTILINE)

CITIES = (
    "bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "chennai", "kochi",
    "cochin", "trivandrum", "thiruvananthapuram", "kozhikode", "calicut",
    "mysuru", "mysore", "noida", "gurugram", "gurgaon", "delhi", "ncr",
    "ahmedabad", "kolkata", "jaipur", "indore", "coimbatore", "remote", "hybrid",
    "thrissur", "kollam", "kannur", "kottayam", "ernakulam", "aluva", "palakkad",
    "mangaluru", "mangalore", "nagpur", "chandigarh", "lucknow", "vizag",
    "visakhapatnam", "vijayawada", "tirupati", "warangal", "surat", "vadodara",
    "bhubaneswar", "trichy", "madurai",
)


def _clean(line: str) -> str:
    return re.sub(r"\s+", " ", (line or "")).strip(" \t-–•·*|,;")


def _first_line(text: str) -> str:
    for line in text.splitlines():
        cleaned = _clean(line)
        if len(cleaned) >= 3:
            return cleaned
    return ""


def _trim_title(value: str) -> str:
    title = _clean(value)
    # Cut on the punctuation people use before adding detail.
    title = re.split(r"\s*[|·•]\s*|\s*[-–—]\s+|\s*,\s*(?:at|in|for|with)\s+", title)[0]
    # ...and on the instruction that usually ends a post's first line.
    title = re.split(
        r"\s*[,.;]?\s*\b(?:send|share|mail|email|kindly|dm|whatsapp|contact|apply|interested)\b",
        title,
        flags=re.IGNORECASE,
    )[0]
    title = re.sub(r"\s+(?:needed|required|wanted|immediately)\.?$", "", title, flags=re.I)
    return title[:70].strip(" ,.;-–")


def company_from_domain(address: str) -> str:
    """`hr@acme-labs.com` -> `Acme Labs`."""
    label = (address or "").split("@")[-1].split(".")[0].lower()
    label = re.sub(r"^(?:hr|careers|jobs|recruit\w*|talent|info|admin|contact)[.\-]?", "", label)
    label = re.sub(r"[.\-_]+", " ", label).strip()
    if not label:
        return ""
    words = []
    for word in label.split():
        words.append(word.upper() if word in {"tcs", "ibm", "hcl", "aws", "hpe", "it"} else word.capitalize())
    return " ".join(words)


def parse_post(text: str) -> dict | None:
    """One pasted post -> a job-shaped dict, or None if it has no address."""
    found = [a for a in EMAIL_RE.findall(text or "") if emails.is_usable(a)]
    if not found:
        return None
    found = [a for a in found if not a.lower().endswith((".png", ".jpg"))]
    if not found:
        return None

    title = ""
    m = TITLE_FIELD.search(text)
    if m:
        title = _trim_title(m.group(1))
    if not title:
        m = TITLE_PHRASE.search(text)
        if m:
            title = _trim_title(m.group(1))
    if not title:
        title = _trim_title(_first_line(text))

    company = ""
    m = COMPANY_FIELD.search(text)
    if m:
        company = _clean(m.group(1))
    if not company:
        m = COMPANY_AT.search(text)
        if m:
            company = _clean(m.group(1))
    if not company:
        company = company_from_domain(found[0])
    if not company:
        company = found[0].split("@")[-1]

    lowered = text.lower()
    location = ", ".join(
        sorted({c for c in CITIES if c in lowered}, key=lambda c: lowered.index(c))
    )
    location = ", ".join(part.title() for part in location.split(", ") if part)[:60]

    exp = None
    m = EXPERIENCE.search(text)
    if m:
        exp = (int(m.group(1)), int(m.group(2)))

    source = "linkedin-post" if "linkedin.com" in lowered else "pasted-post"
    fingerprint = hashlib.sha1(
        (found[0].lower() + "|" + title.lower()).encode()
    ).hexdigest()[:16]

    return {
        "source": source,
        "source_job_id": fingerprint,
        "title": title,
        "company": company,
        "hr_emails": ",".join(dict.fromkeys(a.lower() for a in found)),
        "location": location,
        "jd_text": text.strip()[:8000],
        "exp_lo": exp[0] if exp else None,
        "exp_hi": exp[1] if exp else None,
    }


def split_posts(text: str) -> list[str]:
    """One paste can hold many posts. Prefer explicit separators, else group by
    email: each address-bearing block becomes its own post."""
    if SEPARATOR.search(text or ""):
        return [b for b in SEPARATOR.split(text) if b.strip()]
    blocks: list[str] = []
    current: list[str] = []
    for block in re.split(r"\n\s*\n", text or ""):
        if not block.strip():
            continue
        current.append(block)
        if EMAIL_RE.search(block):
            blocks.append("\n\n".join(current))
            current = []
    if current:
        blocks.append("\n\n".join(current))
    return blocks


def ingest(con, text: str, *, min_score: float = 0.0, write: bool = True) -> dict:
    """Parse pasted text and store the roles worth applying to."""
    stats = {"posts": 0, "no_email": 0, "duplicate": 0, "stored": 0, "dropped": 0, "rows": []}

    for block in split_posts(text):
        stats["posts"] += 1
        job = parse_post(block)
        if job is None:
            stats["no_email"] += 1
            continue

        exists = con.execute(
            "SELECT 1 FROM jobs WHERE source = ? AND source_job_id = ?",
            (job["source"], job["source_job_id"]),
        ).fetchone()
        if exists:
            stats["duplicate"] += 1
            continue

        score, reason, verdict = match.score_job(job["title"], job["company"], job["jd_text"], None)
        if score < min_score or verdict == "drop":
            stats["dropped"] += 1
            continue

        if write:
            db.upsert_job(con, job)
            con.execute(
                """UPDATE jobs SET score = ?, match_reason = ?, status = 'shortlisted'
                   WHERE source = ? AND source_job_id = ?""",
                (score, reason, job["source"], job["source_job_id"]),
            )
            con.commit()
        stats["stored"] += 1
        stats["rows"].append(
            {
                "title": job["title"],
                "company": job["company"],
                "email": job["hr_emails"].split(",")[0],
                "score": score,
            }
        )

    return stats
