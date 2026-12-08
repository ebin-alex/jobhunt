"""Sender identity and resume settings, loaded from `profile.toml`.

Personal details are configuration, not source code. That keeps the repository
publishable and makes the tool reusable by anyone else.

`profile.toml` is gitignored. When it is missing, `profile.example.toml` is used
so a fresh clone still runs - it just signs emails with placeholder details.

Override the path with JOBHUNT_PROFILE=/path/to/profile.toml.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = BASE_DIR / "profile.toml"
EXAMPLE_PROFILE = BASE_DIR / "profile.example.toml"

DEFAULT_RESUME = "resume.pdf"


@dataclass(frozen=True)
class Profile:
    name: str
    email: str
    phone: str
    location: str
    headline: str
    linkedin: str
    github: str
    notice_period: str
    expected_ctc: str
    relocate: str
    last_working_day: str
    resume_dir: Path
    resumes: dict[str, str] = field(default_factory=dict)
    fallback_resume: str = DEFAULT_RESUME
    attachment_names: dict[str, str] = field(default_factory=dict)
    current_ctc: str = ""

    # -- resumes ---------------------------------------------------------

    def resume_for(self, family: str) -> Path:
        """PDF for a role family, falling back when the file is absent."""
        name = self.resumes.get(family) or self.fallback_resume
        path = self.resume_dir / name
        if path.exists():
            return path
        return self.resume_dir / self.fallback_resume

    def attachment_name(self, path: Path) -> str:
        """Recruiters download the file, so the name should read like a CV."""
        return self.attachment_names.get(path.name, path.name)

    # -- templates -------------------------------------------------------

    def placeholders(self) -> dict[str, str]:
        """Values substituted into templates/*.txt at compose time."""
        return {
            "{Sender Name}": self.name,
            "{Sender Email}": self.email,
            "{Sender Phone}": self.phone,
            "{Headline}": self.headline,
            "{Location}": self.location,
            "{LinkedIn}": self.linkedin,
            "{GitHub}": self.github,
            "{Notice Period}": self.notice_period,
            "{Expected CTC}": self.expected_ctc,
            "{Current CTC}": self.current_ctc,
            "{Relocate}": self.relocate,
            "{Last Working Day}": self.last_working_day,
        }


def _path() -> Path:
    override = os.environ.get("JOBHUNT_PROFILE")
    if override:
        return Path(override).expanduser()
    if DEFAULT_PROFILE.exists():
        return DEFAULT_PROFILE
    return EXAMPLE_PROFILE


def load(path: Path | None = None) -> Profile:
    source = path or _path()
    if not source.exists():
        raise FileNotFoundError(
            f"no profile at {source}\n"
            "create one with: cp profile.example.toml profile.toml"
        )
    with source.open("rb") as handle:
        data = tomllib.load(handle)

    identity = data.get("identity", {})
    application = data.get("application", {})
    resumes = data.get("resumes", {})
    attachments = data.get("attachments", {})

    resume_dir = Path(str(resumes.get("dir", "~/Resume"))).expanduser()
    families = {
        key: str(value)
        for key, value in resumes.items()
        if key not in ("dir", "fallback")
    }

    return Profile(
        name=str(identity.get("name", "Your Name")),
        email=str(identity.get("email", "you@example.com")),
        phone=str(identity.get("phone", "")),
        location=str(identity.get("location", "")),
        headline=str(identity.get("headline", "")),
        linkedin=str(identity.get("linkedin", "")),
        github=str(identity.get("github", "")),
        notice_period=str(application.get("notice_period", "Immediate")),
        expected_ctc=str(application.get("expected_ctc", "")),
        current_ctc=str(application.get("current_ctc", "")),
        relocate=str(application.get("relocate", "")),
        last_working_day=str(application.get("last_working_day", "")),
        resume_dir=resume_dir,
        resumes=families,
        fallback_resume=str(resumes.get("fallback", DEFAULT_RESUME)),
        attachment_names={k: str(v) for k, v in attachments.items()},
    )


_cached: Profile | None = None


def get() -> Profile:
    """Cached profile, so hot paths do not re-read the file."""
    global _cached
    if _cached is None:
        _cached = load()
    return _cached
