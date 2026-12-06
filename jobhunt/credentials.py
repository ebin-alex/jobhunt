"""Gmail app-password credentials, shared by SMTP and IMAP code.

Kept in its own module so `mailbox.py` can read the credentials without
importing `send.py` (which imports `mailbox.py` for the pre-send duplicate
check - a cycle otherwise).
"""

from __future__ import annotations

import os
from pathlib import Path

CRED_PATH = Path.home() / ".config" / "jobhunt" / "credentials"


class SendError(RuntimeError):
    pass


def load_credentials() -> tuple[str, str]:
    address = os.environ.get("JOBHUNT_SMTP_USER")
    password = os.environ.get("JOBHUNT_SMTP_PASS")
    if address and password:
        return address, password

    if not CRED_PATH.exists():
        raise SendError(
            f"no credentials at {CRED_PATH}\n"
            "create it with:\n"
            "  address=your@gmail.com\n"
            "  app_password=your 16 char app password\n"
            "then: chmod 600 " + str(CRED_PATH)
        )

    values: dict[str, str] = {}
    for line in CRED_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")

    address = values.get("address") or values.get("user")
    password = values.get("app_password") or values.get("password")
    if not address or not password:
        raise SendError(f"{CRED_PATH} must contain address= and app_password=")
    # Google shows app passwords as four groups of four; the spaces are cosmetic.
    return address, password.replace(" ", "")
