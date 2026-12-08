import ipaddress
import os
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
LEGACY = Path(os.environ.get("LEGACY_DIR", ROOT.parent / "legacy system")).resolve()
STATE = Path(os.environ.get("STATE_DIR", ROOT / ".private")).resolve()
AS_OF = date.fromisoformat(os.getenv("SHIPMENT_AS_OF", "2026-11-20"))
REVIEW_MINUTES = max(0, int(os.getenv("REVIEW_REMINDER_MINUTES", "120")))
RETENTION_DAYS = max(1, int(os.getenv("TICKET_RETENTION_DAYS", "90")))
SESSION_HOURS = 8
PUBLIC_URL = os.getenv("APP_URL", "http://127.0.0.1:8000").rstrip("/")
SECURE_COOKIE = urlsplit(PUBLIC_URL).scheme == "https"
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
BOT_BASE = os.getenv("TELEGRAM_API_BASE", "http://127.0.0.1:8082").rstrip("/")
SYNTHETIC_TELEGRAM = os.getenv("TELEGRAM_SYNTHETIC_DEMO", "0") == "1"
SMTP_HOST = os.getenv("SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1026"))
WORKER = os.getenv("RUN_WORKER", "1") == "1"


def local_host(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "host.docker.internal"


def bot_enabled():
    parsed = urlsplit(BOT_BASE)
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,150}", TOKEN) or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
        return False
    if local_host(parsed.hostname):
        return parsed.scheme in {"http", "https"}
    return SYNTHETIC_TELEGRAM and parsed.scheme == "https" and parsed.netloc == "api.telegram.org"


def overseas_demo():
    return urlsplit(BOT_BASE).hostname == "api.telegram.org"

