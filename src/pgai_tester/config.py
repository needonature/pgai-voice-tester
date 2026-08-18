"""Environment configuration and the dialing guardrail.

The one genuinely dangerous thing this project can do is call the wrong number,
so `assert_dialable` is a hard failure with no bypass flag.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
CALLS_DIR = REPO_ROOT / "calls"
SCENARIOS_DIR = REPO_ROOT / "scenarios"
PROMPTS_DIR = REPO_ROOT / "prompts"

E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        if default is None:
            raise RuntimeError(f"{name} is not set. Copy .env.example to .env and fill it in.")
        return default
    return value


ALLOWED = frozenset(n.strip() for n in env("ALLOWED_DESTINATIONS", "+18054398008").split(",") if n.strip())


def assert_dialable(number: str) -> str:
    """Return `number` normalized, or raise if it is not on the allowlist."""
    normalized = number.strip().replace(" ", "").replace("-", "")
    if not E164.match(normalized):
        raise RuntimeError(f"{number!r} is not valid E.164 (expected e.g. +18054398008)")
    if normalized not in ALLOWED:
        raise RuntimeError(
            f"Refusing to dial {normalized}: not in ALLOWED_DESTINATIONS ({', '.join(sorted(ALLOWED))})"
        )
    return normalized


def caller_id() -> str:
    """The single number every test call is placed from."""
    number = env("TWILIO_CALLER_ID")
    if not E164.match(number):
        raise RuntimeError(f"TWILIO_CALLER_ID={number!r} is not valid E.164.")
    return number


def public_host() -> str:
    return env("PUBLIC_HOST").replace("https://", "").replace("wss://", "").rstrip("/")
