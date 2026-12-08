"""Local setup, source verification and individual deletion tools."""
import argparse
from getpass import getpass
import re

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
    commands.add_parser("retention", help="Apply ticket, session and audit retention")
    commands.add_parser("purge-ticket", help="Delete a resolved ticket from active workflow storage")
    args = parser.parse_args()
    state = config.STATE / "telegram-synthetic" if config.overseas_demo() else config.STATE
    if args.command in {"inspect-sources", "link-simulator-contacts"}:
        if args.command == "link-simulator-contacts" and config.overseas_demo():
            parser.error("Simulator contacts are available only in local mode.")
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
    if args.command == "bootstrap-admin":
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

