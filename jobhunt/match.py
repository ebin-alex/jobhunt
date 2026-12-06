"""Score jobs against the candidate profile and hard-drop the obvious no-hops.

The point is not to rank hundreds of jobs. It is to stop you spending 20 minutes
on a 'Solution Architect - 14 to 20 years' posting because it happened to
mention Linux.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from . import db

# --------------------------------------------------------------------------
# What he can actually defend in an interview (from ~/Resume/resume.tex).
# --------------------------------------------------------------------------

# family -> (keywords, title points). Points differ because a title hit is not
# equally meaningful: "Linux Administrator" is his actual job, "SOC Analyst" is
# an adjacent role he would need to grow into.
TITLE_FAMILIES: dict[str, tuple[tuple[str, ...], float]] = {
    "linux-admin": (
        (
            "linux administrator", "linux admin", "system administrator", "system admin",
            "sysadmin", "server administrator", "server admin", "unix administrator",
            "linux engineer", "systems engineer", "system engineer",
        ),
        45.0,
    ),
    "noc": (
        (
            "noc", "network operations", "monitoring engineer", "observability",
            "production support", "site reliability",
        ),
        42.0,
    ),
    "cloud-support": (
        (
            "cloud support", "cloud engineer", "cloud operations", "cloud administrator",
            "aws", "azure administrator", "infrastructure engineer", "devops engineer",
            "devops", "platform engineer",
        ),
        40.0,
    ),
    "tech-support": (
        (
            "technical support", "application support", "support engineer", "l1 support",
            "l2 support", "service desk", "helpdesk", "help desk", "it support",
            "customer support engineer", "implementation engineer", "implementation specialist",
        ),
        38.0,
    ),
    "dc-ops": (
        (
            "data center", "datacenter", "dc operations", "dc engineer", "hardware engineer",
            "field engineer", "commissioning engineer",
        ),
        38.0,
    ),
    "network": (
        (
            "network engineer", "network administrator", "network support",
            "network l1", "network l2", "network technician", "networking engineer",
            "network",
        ),
        35.0,
    ),
    # Adjacent, not his current job. Deliberately capped below the 45 threshold
    # on its own so it needs strong skill overlap to surface.
    "security": (("soc analyst", "security analyst", "security operations"), 30.0),
}

# Strong, verifiable skills. Weight = how much a JD mentioning it should lift you.
SKILLS: dict[str, int] = {
    "linux": 10, "rhel": 8, "almalinux": 8, "ubuntu": 6, "debian": 6, "centos": 5,
    "aws": 8, "ec2": 6, "vpc": 5, "iam": 4, "azure": 4,
    "ipmi": 8, "idrac": 8, "ilo": 8, "bmc": 7, "pxe": 8, "ipxe": 7,
    "zabbix": 7, "nagios": 6, "monitoring": 5, "observability": 4,
    "python": 6, "bash": 5, "shell": 4, "automation": 5,
    "tcp/ip": 5, "dns": 5, "dhcp": 4, "vlan": 4, "vpn": 4, "load balanc": 4,
    "nginx": 5, "apache": 4, "mysql": 4, "php-fpm": 3, "cpanel": 5, "whm": 4,
    "proxmox": 5, "vmware": 5, "virtualization": 4, "docker": 4,
    "lvm": 4, "raid": 4, "nfs": 4, "rsync": 3, "backup": 3,
    "selinux": 4, "firewall": 4, "iptables": 4, "ssh": 3, "ssl": 3, "tls": 3,
    "incident": 4, "rca": 4, "troubleshoot": 5, "datacenter": 5, "bare metal": 6,
    "kernel": 4, "systemd": 4, "git": 3,
    # Stretch, still worth surfacing
    "kubernetes": 3, "terraform": 3, "ansible": 3, "jenkins": 2, "ci/cd": 3,
}

SENIORITY_WORDS = (
    "senior", "sr.", "lead", "principal", "architect", "manager", "head of",
    "director", "vp ", "vice president", "chief", "staff engineer", "technical lead",
)

# Roles that are simply a different profession. Matched as whole words so
# "intern" does not fire on "Internetworking" and "qa" does not fire on "Qatar".
OFF_PROFILE = (
    "sales", "business development", "marketing", "content writer", "copywriter",
    "graphic design", "ui/ux", "ux", "recruiter", "talent acquisition", "hr",
    "accountant", "finance", "legal", "lawyer", "dental", "nurse", "teacher",
    "civil engineer", "mechanical", "rebar", "bim", "cad", "quantity survey",
    "data scientist", "machine learning", "ai engineer", "ml engineer",
    "data engineer", "data analyst", "android", "ios developer", "full stack",
    "frontend", "front end", "react", "flutter", "php developer", "java developer",
    ".net", "dotnet", "sap", "oracle apps", "servicenow", "shopify", "seo",
    "video editor", "animator", "3d", "qa", "quality assurance", "tester",
    "test engineer", "backend", "back end", "software engineer", "developer",
    "programmer", "intern", "presales", "pre-sales", "pre sales",
    "solution architect", "enterprise architect", "product manager",
    "project manager", "scrum master", "business analyst",
)

OFF_PROFILE_RE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in OFF_PROFILE) + r")\b", re.IGNORECASE
)

YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|–|—|to)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)",
    re.IGNORECASE,
)
EXPERIENCE_CONTEXT = re.compile(r"\b(experience|exp|minimum|at least|required)\b", re.I)
MAX_YEARS_OK = 3


def _years_required(text: str) -> int | None:
    """Minimum years of experience demanded, ignoring 'in business 20 years'.

    Only counts a year figure when it appears near words like experience /
    minimum / required, so company-history blurbs don't disqualify a good job.
    """
    lowest: int | None = None
    for m in YEARS_RE.finditer(text):
        lo = int(m.group(1))
        if lo > 25:
            continue
        window = text[max(0, m.start() - 90) : m.end() + 90]
        if not EXPERIENCE_CONTEXT.search(window):
            continue
        lowest = lo if lowest is None else min(lowest, lo)
    return lowest


def _closing_passed(closes_at: str | None) -> bool:
    if not closes_at:
        return False
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d-%m-%Y", "%d %B %Y"):
        try:
            return datetime.strptime(closes_at.strip(), fmt).date() < date.today()
        except ValueError:
            continue
    return False


def score_job(title: str, company: str, jd_text: str, closes_at: str | None) -> tuple[float, str, str]:
    """Return (score 0-100, reason, verdict) where verdict is keep|drop."""
    title_l = (title or "").lower()
    body = f"{title_l} {jd_text or ''}".lower()
    reasons: list[str] = []
    penalties: list[str] = []

    # ---- hard drops -------------------------------------------------------
    if _closing_passed(closes_at):
        return 0.0, "closing date already passed", "drop"

    for word in SENIORITY_WORDS:
        if word in title_l:
            return 0.0, f"seniority mismatch ('{word.strip()}' in title)", "drop"

    off = OFF_PROFILE_RE.search(title_l)
    if off:
        return 0.0, f"off-profile role ('{off.group(1)}')", "drop"

    years = _years_required(f"{title_l} {jd_text or ''}")
    if years is not None and years > MAX_YEARS_OK:
        return 0.0, f"asks for {years}+ years (you have ~1)", "drop"

    # ---- title family -----------------------------------------------------
    title_points = 0.0
    matched_family = None
    for family, (keywords, points) in TITLE_FAMILIES.items():
        hits = [k for k in keywords if k in title_l]
        if hits:
            title_points = max(title_points, points)
            matched_family = family
            reasons.append(f"title matches {family} ('{hits[0]}')")
            break

    if matched_family is None:
        # Partial credit: an infra-ish title we didn't enumerate.
        if any(k in title_l for k in ("admin", "support", "engineer", "operations", "infrastructure")):
            title_points = 20.0
            reasons.append("generic infra title")
        else:
            penalties.append("title not in target families")

    # ---- skills -----------------------------------------------------------
    hit_skills: list[tuple[str, int]] = []
    for skill, weight in SKILLS.items():
        if skill in body:
            hit_skills.append((skill, weight))
    hit_skills.sort(key=lambda x: -x[1])
    raw = sum(w for _, w in hit_skills)
    # 45+ weighted points is a strong overlap; cap there.
    skill_points = min(40.0, raw * 1.15)

    if hit_skills:
        top = ", ".join(s for s, _ in hit_skills[:6])
        reasons.append(f"skills: {top}")
    else:
        penalties.append("no matching skills in JD")

    # ---- experience fit ---------------------------------------------------
    exp_points = 0.0
    if re.search(r"\b(fresher|entry.level|0\s*-\s*[12]\s*year|1\s*-\s*[23]\s*year)", body):
        exp_points = 15.0
        reasons.append("junior-friendly experience band")
    elif years is not None:
        exp_points = 10.0 if years <= 2 else 5.0

    total = max(0.0, min(100.0, title_points + skill_points + exp_points))
    if penalties:
        reasons.append("; ".join(penalties))

    verdict = "keep" if total >= 45 else "drop"
    return round(total, 1), " | ".join(reasons), verdict


def score_all(con, *, rescore: bool = False) -> dict:
    """Score every job in the DB, storing score/reason/status."""
    where = "" if rescore else "WHERE score IS NULL"
    rows = con.execute(
        f"SELECT id, title, company, jd_text, closes_at, status FROM jobs {where}"
    ).fetchall()

    kept = dropped = 0
    for row in rows:
        score, reason, verdict = score_job(
            row["title"], row["company"], row["jd_text"], row["closes_at"]
        )
        status = row["status"]
        if status in ("new", "dropped", "shortlisted"):
            status = "shortlisted" if verdict == "keep" else "dropped"
        con.execute(
            "UPDATE jobs SET score = ?, match_reason = ?, status = ? WHERE id = ?",
            (score, reason, status, row["id"]),
        )
        kept += verdict == "keep"
        dropped += verdict == "drop"

    con.commit()
    return {"scored": len(rows), "shortlisted": kept, "dropped": dropped}
