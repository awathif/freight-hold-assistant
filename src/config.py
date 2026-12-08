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
PERSONAL_TELEGRAM_TEST = os.getenv("TELEGRAM_PERSONAL_TEST", "0") == "1"
TELEGRAM_TEST_CHAT_ID = os.getenv("TELEGRAM_TEST_CHAT_ID", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_INPUT_PRICE = os.getenv("OPENAI_INPUT_PRICE_USD_PER_MILLION", "0.15")
OPENAI_OUTPUT_PRICE = os.getenv("OPENAI_OUTPUT_PRICE_USD_PER_MILLION", "0.60")
SMTP_HOST = os.getenv("SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1026"))
WORKER = os.getenv("RUN_WORKER", "1") == "1"


def local_host(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "host.docker.internal"


def personal_telegram_test():
    parsed = urlsplit(BOT_BASE)
    return (
        PERSONAL_TELEGRAM_TEST
        and parsed.scheme == "https"
        and parsed.netloc == "api.telegram.org"
        and not parsed.path and not parsed.query and not parsed.fragment
        and re.fullmatch(r"[1-9]\d{0,18}", TELEGRAM_TEST_CHAT_ID) is not None
    )


def bot_enabled():
    parsed = urlsplit(BOT_BASE)
    if PERSONAL_TELEGRAM_TEST and not personal_telegram_test():
        return False
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,150}", TOKEN) or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
        return False
    if local_host(parsed.hostname):
        return parsed.scheme in {"http", "https"}
    return personal_telegram_test() or (
        SYNTHETIC_TELEGRAM and parsed.scheme == "https" and parsed.netloc == "api.telegram.org"
    )


def overseas_demo():
    return urlsplit(BOT_BASE).hostname == "api.telegram.org" and not personal_telegram_test()
