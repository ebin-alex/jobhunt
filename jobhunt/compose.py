"""Compose tailored applications and write them as .eml files.

Nothing here sends mail. `compose` only ever writes drafts to queue/ so you can
open them in Thunderbird, or approve them for send.py in the next phase.
"""

from __future__ import annotations

import re
from email.message import EmailMessage
from pathlib import Path

from . import db, emails, profile
from .match import TITLE_FAMILIES

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = BASE_DIR / "templates"
QUEUE_DIR = BASE_DIR / "queue"

# Achievement bullets, keyed by what the JD actually asked for. Only verifiable
# claims from the resume appear here.
BULLETS: list[tuple[tuple[str, ...], str]] = [
    (
        ("linux", "rhel", "almalinux", "ubuntu", "debian", "centos", "systemd"),
        "- Administer 2,000+ enterprise bare-metal servers (AMD EPYC / Intel Xeon) on "
        "AlmaLinux, RHEL and Ubuntu across EU, NA, SA and APAC at 99.9% SLA.",
    ),
    (
        ("ipmi", "idrac", "ilo", "bmc", "pxe", "ipxe", "firmware", "bios"),
        "- Diagnose BMC/IPMI faults across HPE iLO, Dell iDRAC and Supermicro, and "
        "automate bare-metal OS builds via PXE/iPXE, including BIOS and NIC firmware updates.",
    ),
    (
        ("aws", "ec2", "vpc", "ebs", "iam", "cloud", "azure"),
        "- Provision and troubleshoot AWS (EC2, VPC, EBS, IAM), DigitalOcean, OVHcloud "
        "and Proxmox/VMware workloads, including migrations and resource tuning.",
    ),
    (
        ("python", "bash", "shell", "automation", "script", "ansible"),
        "- Build Python CLI tools, SQLite extractors and systemd daemons that automate "
        "machine qualification audits, cutting manual triage time by 40%.",
    ),
    (
        ("zabbix", "nagios", "monitoring", "observability", "alert"),
        "- Onboard servers and client sites into Zabbix, tune triggers and thresholds, "
        "and triage alerts before they reach customers.",
    ),
    (
        ("network", "tcp/ip", "dns", "dhcp", "vlan", "vpn", "routing", "ccna"),
        "- Troubleshoot TCP/IP, VLAN, VPN, DNS, DHCP and load balancing with tcpdump, "
        "mtr and iperf3 to isolate faults across OS, network and hardware layers.",
    ),
    (
        ("nginx", "apache", "mysql", "php", "cpanel", "whm", "hosting", "litespeed"),
        "- Administer Nginx, Apache, LiteSpeed, PHP-FPM and MySQL stacks with cPanel/WHM, "
        "Plesk and WHMCS, resolving DNS, mail and application performance tickets.",
    ),
    (
        ("security", "selinux", "firewall", "iptables", "hardening", "soc"),
        "- Harden hosts with SELinux, fail2ban, SSH hardening and iptables/UFW, and own "
        "kernel patching and incident response.",
    ),
    (
        ("storage", "lvm", "raid", "nfs", "backup", "disaster", "dr"),
        "- Manage LVM, RAID and NVMe/SMART diagnostics, NFS exports, rsync backups and "
        "disaster-recovery migrations with cron-scheduled jobs.",
    ),
    (
        ("incident", "rca", "root cause", "troubleshoot", "support"),
        "- Own incident triage and root-cause analysis for production outages, isolating "
        "faults across OS, network and hardware layers and driving restoration.",
    ),
]


def family_for(title: str) -> str:
    title_l = (title or "").lower()
    for family, (keywords, _points) in TITLE_FAMILIES.items():
        if any(k in title_l for k in keywords):
            return family
    return "linux-admin"


def select_bullets(jd_text: str, limit: int = 4) -> list[str]:
    """Pick the achievement bullets whose keywords the JD actually mentions."""
    body = (jd_text or "").lower()
    scored: list[tuple[int, int, str]] = []
    for order, (keywords, bullet) in enumerate(BULLETS):
        hits = sum(1 for k in keywords if k in body)
        if hits:
            scored.append((hits, -order, bullet))
    scored.sort(reverse=True)
    picked = [b for _, _, b in scored[:limit]]
    if len(picked) < 3:
        # Fall back to the two strongest, always-true claims.
        for fallback in (BULLETS[0][1], BULLETS[3][1]):
            if fallback not in picked:
                picked.append(fallback)
            if len(picked) >= 3:
                break
    return picked[:limit]


SUBJECT_NOISE = (
    r"\s*[-–|(]\s*(male|female)\s*(&|and|/)\s*(male|female)\s*\)?",
    r"\s*[-–|(]\s*(male|female)\s*\)?",
    r"\s*[-–|(]\s*\d+\s*[-–]\s*\d+\s*(?:yrs?|years?)\s*(?:exp(?:erience)?)?\s*\)?",
    r"\s*[-–|(]\s*\d+\s*\+?\s*(?:yrs?|years?)\s*(?:exp(?:erience)?)?\s*\)?",
    r"\s*[-–|]\s*immediate\s+joiner",
    r"\s*[-–|]\s*urgent(?:ly)?(?:\s+hiring)?",
    r"\s*[-–|]\s*remote",
    r"\s*[-–|]\s*(?:full|part)[- ]?time",
    r"^\s*urgent(?:ly)?\s+hiring\s*[-–:|]\s*",
)
SUBJECT_NOISE_RE = [re.compile(p, re.IGNORECASE) for p in SUBJECT_NOISE]


def clean_title(title: str) -> str:
    """Strip recruiting noise from a board title.

    Boards publish things like 'TECHNICAL SUPPORT ENGINEER- MALE & FEMALE' and
    'DevOps Engineer | 0-2 YRS EXP'. Putting that in a subject line makes the
    email look like a bulk blast, so it is removed before composing.
    """
    text = " ".join((title or "").split())
    for pattern in SUBJECT_NOISE_RE:
        text = pattern.sub("", text)
    text = text.strip(" -–|:,(")
    # Boards also shout. Normalise to sentence case unless it is an acronym.
    if text and (text.isupper() or text.islower()):
        words = []
        for word in text.split():
            if word.isupper() and len(word) > 1 and not word.isalpha():
                words.append(word)
            elif word.upper() in {"AWS", "SOC", "NOC", "L2", "L3", "IT", "L1", "SQL", "API", "GCP"}:
                words.append(word.upper())
            else:
                words.append(word.capitalize())
        text = " ".join(words)
    return text or " ".join((title or "").split())


def subject_for(title: str, company: str) -> str:
    return f"Application for {clean_title(title)} - {profile.get().name}"


LEGAL_SUFFIX = re.compile(
    r"\s*[\(\[]?\s*(p\)?\s*ltd|pvt\.?\s*ltd|private\s+limited|limited|ltd|llp|inc|corp|co)"
    r"\.?\s*[\)\]]?\.?$",
    re.IGNORECASE,
)


def prose_company(name: str) -> str:
    """'Acme Systems (P) Ltd' -> 'Acme Systems', so the body reads
    '...help Acme Systems' infrastructure team' instead of '(P) Ltd's'."""
    cleaned = LEGAL_SUFFIX.sub("", (name or "").strip())
    return cleaned.strip(" -,") or (name or "").strip()


def render_body(template_name: str, title: str, company: str, jd_text: str) -> str:
    template = (TEMPLATE_DIR / template_name).read_text(encoding="utf-8")
    bullets = "\n".join(select_bullets(jd_text))
    body = (
        template.replace("{Job Title}", title.strip())
        .replace("{Company Name}", prose_company(company))
        .replace("{skills_bullets}", bullets)
    )
    for placeholder, value in profile.get().placeholders().items():
        body = body.replace(placeholder, value)
    return body


def attachment_name(path: Path) -> str:
    """Recruiters download the file, so the filename should read like a CV."""
    return profile.get().attachment_name(path)


def resume_path(family: str) -> Path:
    return profile.get().resume_for(family)


def _safe_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40] or "company"


def build_eml(to_addr: str, subject: str, body: str, attachment: Path) -> EmailMessage:
    sender = profile.get()
    msg = EmailMessage()
    msg["From"] = f"{sender.name} <{sender.email}>"
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Reply-To"] = sender.email
    msg.set_content(body)
    data = attachment.read_bytes()
    msg.add_attachment(
        data, maintype="application", subtype="pdf", filename=attachment_name(attachment)
    )
    return msg


def compose_job(con, job, *, dry_run: bool = True, force: bool = False) -> dict:
    """Compose one application. Returns a small result dict."""
    already = con.execute(
        "SELECT id, status FROM applications WHERE job_id = ? AND status != 'skipped'",
        (job["id"],),
    ).fetchone()
    if already and not force:
        return {"job_id": job["id"], "status": "skipped", "reason": "already composed"}

    to_addr = emails.best_email(job["hr_emails"] or "")
    if not to_addr:
        return {"job_id": job["id"], "status": "skipped", "reason": "no HR email"}

    family = family_for(job["title"])
    template_name = f"{family}.txt"
    if not (TEMPLATE_DIR / template_name).exists():
        template_name = "linux-admin.txt"

    subject = subject_for(job["title"], job["company"])
    body = render_body(template_name, job["title"], job["company"], job["jd_text"])
    attachment = resume_path(family)

    eml_path = None
    if dry_run:
        QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        eml_path = QUEUE_DIR / f"{job['id']:04d}-{_safe_name(job['company'])}.eml"
        msg = build_eml(to_addr, subject, body, attachment)
        eml_path.write_bytes(bytes(msg))

    con.execute(
        """
        INSERT INTO applications (job_id, template, resume_variant, to_addr, subject,
                                  body, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'draft', ?)
        """,
        (
            job["id"],
            template_name,
            attachment.name,
            to_addr,
            subject,
            body,
            db.now_iso(),
        ),
    ) if not already else con.execute(
        """
        UPDATE applications
        SET template = ?, resume_variant = ?, to_addr = ?, subject = ?, body = ?
        WHERE id = ?
        """,
        (template_name, attachment.name, to_addr, subject, body, already["id"]),
    )
    con.commit()
    return {
        "job_id": job["id"],
        "status": "drafted",
        "to": to_addr,
        "template": template_name,
        "eml": str(eml_path) if eml_path else None,
    }


def _read_fragments(path: Path) -> list[str]:
    if not path.exists():
        return []
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().lower()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def load_exclusions() -> list[str]:
    """Company blocklist.

    `exclude.txt` is published and holds only examples; `exclude.local.txt` is
    gitignored and holds the real one (your current employer, old clients...).
    Both are merged so the repo stays publishable.
    """
    fragments = _read_fragments(BASE_DIR / "exclude.txt")
    fragments += _read_fragments(BASE_DIR / "exclude.local.txt")
    return list(dict.fromkeys(fragments))


def is_excluded(company: str, exclusions: list[str]) -> bool:
    key = db.company_key(company)
    return any(fragment in key for fragment in exclusions)


def compose_batch(con, *, min_score: float = 55, limit: int = 40, dry_run: bool = True) -> list[dict]:
    exclusions = load_exclusions()
    rows = con.execute(
        """
        SELECT * FROM jobs
        WHERE status = 'shortlisted' AND score >= ?
          AND hr_emails IS NOT NULL AND hr_emails != ''
          AND id NOT IN (SELECT job_id FROM applications WHERE job_id IS NOT NULL)
        ORDER BY score DESC, closes_at ASC
        """,
        (min_score,),
    ).fetchall()

    # One application per company: the best-scoring role for that employer.
    picked: list = []
    seen_companies: set[str] = set()
    for row in rows:
        if is_excluded(row["company"], exclusions):
            continue
        key = db.company_key(row["company"])
        if key in seen_companies:
            continue
        seen_companies.add(key)
        picked.append(row)
        if len(picked) >= limit:
            break

    return [compose_job(con, row, dry_run=dry_run) for row in picked]
