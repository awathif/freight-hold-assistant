"""Local setup, source verification and individual deletion tools."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
from getpass import getpass
import re
from urllib.parse import urlsplit

import httpx

from . import config
from .app import build_runtime
from .shipment import rows
from .store import Store, audit, now


def main():
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bootstrap-admin", help="Create the first local admin using an interactive password")
    commands.add_parser("inspect-sources", help="Build the caches and report masked source counts")
    commands.add_parser("link-simulator-contacts", help="Link the pre-validated local simulator contacts")
    commands.add_parser("telegram-test-chat-id", help="Read the latest private chat ID for your Telegram test bot")
    commands.add_parser("retention", help="Apply ticket, session and audit retention")
    commands.add_parser("purge-ticket", help="Delete a resolved ticket from active workflow storage")
    commands.add_parser("ai-costs", help="Report recorded AI draft token usage and estimated costs")
    args = parser.parse_args()
    state = config.STATE / "telegram-synthetic" if config.overseas_demo() else config.STATE
    if args.command == "telegram-test-chat-id":
        if config.BOT_BASE != "https://api.telegram.org":
            parser.error("Set TELEGRAM_API_BASE=https://api.telegram.org in .env first.")
        if not re.fullmatch(r"[A-Za-z0-9:_-]{1,150}", config.TOKEN):
            parser.error("Set a valid TELEGRAM_BOT_TOKEN in the private .env file.")
        client = httpx.Client(trust_env=False, timeout=httpx.Timeout(10, connect=5), follow_redirects=False)
        try:
            response = client.post(
                f"{config.BOT_BASE}/bot{config.TOKEN}/getUpdates",
                json={"limit": 25, "timeout": 0, "allowed_updates": ["message"]},
            )
        except httpx.HTTPError:
            parser.error("Telegram API request failed; check network access and the bot token.")
        finally:
            client.close()
        if response.status_code >= 400 or response.is_redirect:
            parser.error(f"Telegram returned HTTP {response.status_code}; check the bot token and try again.")
        try:
            data = response.json()
        except ValueError:
            parser.error("Telegram returned an invalid response.")
        updates = data.get("result") if isinstance(data, dict) and data.get("ok") is True else None
        if not isinstance(updates, list):
            parser.error("Telegram did not return updates; check the bot token and try again.")
        chat_id = None
        for update in reversed(updates):
            message = update.get("message") if isinstance(update, dict) else None
            chat = message.get("chat") if isinstance(message, dict) else None
            candidate = chat.get("id") if isinstance(chat, dict) and chat.get("type") == "private" else None
            if type(candidate) is int and candidate > 0:
                chat_id = candidate
                break
        if chat_id is None:
            parser.error("No private message found. Send /start to your bot, stop the app, and retry.")
        print(chat_id)
        return
    if args.command in {"inspect-sources", "link-simulator-contacts"}:
        if args.command == "link-simulator-contacts":
            local_bot = config.local_host(urlsplit(config.BOT_BASE).hostname or "")
            if config.overseas_demo() or config.PERSONAL_TELEGRAM_TEST or not local_bot:
                parser.error("Simulator contacts can be imported only when using the local Telegram simulator.")
        runtime = build_runtime()
        try:
            if args.command == "inspect-sources":
                data = runtime.shipments
                print(f"Jobs {len(data.jobs)}, resolved owners {sum(bool(j.owner) for j in data.jobs.values())}")
                print(f"Indexed sections {len(runtime.knowledge.chunks)}, current procedures {len(runtime.knowledge.versions)}")
                print(f"Linked PDF pages {sum(len(j.documents) for j in data.jobs.values())}")
                print(f"Import warnings {dict(data.warnings)}, knowledge warnings {runtime.knowledge.warnings}")
                return
            store = runtime.store
            with store.open() as db:
                admin = db.execute("SELECT id,name FROM users WHERE role='admin' AND enabled=1 ORDER BY id LIMIT 1").fetchone()
            if not admin or not store.login(admin["name"], getpass("Admin password: ")):
                parser.error("Authenticate as the first active administrator.")
            inputs = rows(config.LEGACY / "company_files" / "telegram_contacts.csv")
            valid = [(store.chat_key(row["chat_id"]), row["party_id"]) for row in inputs
                     if row["party_id"] in runtime.shipments.customers and re.fullmatch(r"[1-9]\d{0,18}", row["chat_id"])]
            with store.open(write=True) as db:
                total = 0
                for key, party in valid:
                    total += db.execute("INSERT OR IGNORE INTO links VALUES (?,?,?,?)", (key, party, now(), admin["id"])).rowcount
                audit(db, admin["id"], "simulator_links_imported", detail=f"{total} links")
            print(f"Added {total} verified simulator links.")
        finally:
            runtime.close()
        return
    store = Store(state)
    if args.command == "ai-costs":
        with store.open() as db:
            usage = db.execute("""SELECT moment,model,input_tokens,output_tokens,input_cost_usd,output_cost_usd
                FROM ai_usage ORDER BY moment,model""").fetchall()
        totals = {}
        for row in usage:
            month = datetime.fromtimestamp(row["moment"], timezone.utc).strftime("%Y-%m")
            bucket = totals.setdefault((month, row["model"]), {
                "input_tokens": 0, "output_tokens": 0,
                "input_cost": Decimal(0), "output_cost": Decimal(0),
            })
            bucket["input_tokens"] += row["input_tokens"]
            bucket["output_tokens"] += row["output_tokens"]
            bucket["input_cost"] += Decimal(row["input_cost_usd"])
            bucket["output_cost"] += Decimal(row["output_cost_usd"])
        if not totals:
            print("No AI draft usage recorded.")
        else:
            print("Month (UTC)  Model           Input tokens  Output tokens  Input USD       Output USD      Total USD")
            for (month, model), row in sorted(totals.items()):
                input_cost = row["input_cost"]
                output_cost = row["output_cost"]
                print(f"{month:<12} {model:<15} {row['input_tokens']:>12} {row['output_tokens']:>14} "
                      f"{input_cost:>14.10f} {output_cost:>14.10f} {input_cost + output_cost:>14.10f}")
    elif args.command == "bootstrap-admin":
        username = input("Admin username: ").strip()
        address = input("Staff email: ").strip()
        secret = getpass("Password (12+ characters): ")
        if secret != getpass("Repeat password: "):
            parser.error("Passwords differ.")
        try:
            store.add_user(username, secret, "admin", address, bootstrap=True)
        except ValueError as error:
            parser.error(str(error))
        print("Administrator created.")
    elif args.command == "retention":
        store.retention()
        print("Workflow retention applied.")
    elif args.command == "purge-ticket":
        tid = input("Ticket ID: ").strip()
        if not re.fullmatch(r"[0-9a-f]{16}", tid):
            parser.error("Use a valid ticket ID.")
        admin_name = input("Admin username: ").strip()
        token = store.login(admin_name, getpass("Admin password: "))
        user = store.user(token)
        if not user or user["role"] != "admin":
            parser.error("Administrator authentication failed.")
        with store.open(write=True) as db:
            removed = db.execute("""DELETE FROM tickets WHERE id=? AND status IN ('Closed','Sent','Rejected','Delivery failed')""", (tid,)).rowcount
            if not removed:
                parser.error("Ticket is unavailable for deletion. Resolve any delivery uncertainty first.")
            db.execute("DELETE FROM audit WHERE ticket=?", (tid,))
            db.execute("DELETE FROM sessions WHERE token=?", (store.token_hash(token),))
            audit(db, user["id"], "resolved_ticket_purged")
        print("Ticket content and linked workflow audit rows deleted.")


if __name__ == "__main__":
    main()
