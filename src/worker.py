from dataclasses import replace
from email.message import EmailMessage
import json
import logging
import secrets
import smtplib
import sqlite3
from threading import Event, Lock, Thread

import httpx

from . import config
from .ai_drafting import DraftGenerationError, PROMPT_VERSION, configured_drafter
from .harness import draft_reply
from .store import audit, now

GENERIC_REPLY = "Please contact our operations team through your usual verified channel so we can assist."
SECURE_NOTICE = "We are reviewing your request. Please contact our operations team through your usual verified channel for shipment details."
REVIEW_STATES = {"New", "Pending review", "Manual reply needed"}
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class Runtime:
    def __init__(self, store, shipments, knowledge, drafter=None):
        self.store = store
        self.shipments = shipments
        self.knowledge = knowledge
        self.drafter = drafter or configured_drafter()
        self.stop = Event()
        self.knowledge_lock = Lock()
        self.worker = None
        self.bot_state = "connecting" if config.bot_enabled() else "disabled"
        self.poll_after = 0
        self.telegram = httpx.Client(trust_env=False, timeout=httpx.Timeout(5, connect=3), follow_redirects=False)

    def start(self):
        self.worker = Thread(target=self.loop, name="freight-queue", daemon=True)
        self.worker.start()

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(12)
        self.telegram.close()
        self.drafter.close()

    def ingest(self, updates, advance=True):
        db_path = self.store
        with db_path.open(write=True) as db:
            offset = 0
            original_offset = 0
            if advance:
                previous = db.execute("SELECT value FROM settings WHERE key='telegram_offset'").fetchone()
                offset = original_offset = int(previous[0]) if previous else 0
            for update in updates:
                if not isinstance(update, dict):
                    continue
                update_id = update.get("update_id")
                if type(update_id) is not int or not 0 <= update_id < 2**63 - 1:
                    continue
                if advance and update_id < offset:
                    continue
                offset = max(offset, update_id + 1)
                msg = update.get("message") or {}
                if not isinstance(msg, dict):
                    continue
                chat = msg.get("chat") or {}
                if not isinstance(chat, dict):
                    continue
                text = msg.get("text")
                chat_id = chat.get("id")
                if chat.get("type") != "private" or not isinstance(text, str) or not text.strip() or type(chat_id) is not int:
                    continue
                if config.personal_telegram_test() and str(chat_id) != config.TELEGRAM_TEST_CHAT_ID:
                    continue
                stored_update_id = update_id
                if config.personal_telegram_test():
                    source_update = f"{config.BOT_BASE}\x00{config.TOKEN}\x00{update_id}"
                    stored_update_id = int(db_path.chat_key(source_update)[-16:], 16) & (2**63 - 1)
                key = db_path.chat_key(chat_id)
                ticket = secrets.token_hex(8)
                t = now()
                inserted = db.execute("""INSERT OR IGNORE INTO tickets(id,update_id,status,created,updated,chat_key,chat,message)
                    VALUES (?,?,'New',?,?,?,?,?)""",
                    (ticket, stored_update_id, t, t, key, db_path.lock(str(chat_id)), db_path.lock(text[:4096])))
                if inserted.rowcount:
                    audit(db, None, "telegram_received", ticket)
            if advance:
                db.execute("INSERT INTO settings VALUES ('telegram_offset',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(offset),))
                if offset > original_offset:
                    db.execute("""INSERT INTO settings VALUES ('telegram_last_update',?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(now()),))

    def next_draft(self):
        store = self.store
        with store.open() as db:
            ticket = db.execute("SELECT * FROM tickets WHERE status='New' ORDER BY created LIMIT 1").fetchone()
            if not ticket:
                return False
            link = db.execute("SELECT party FROM links WHERE chat_key=?", (ticket["chat_key"],)).fetchone()
        owner = link["party"] if link else None
        generated = None
        usage = None
        try:
            with self.knowledge_lock:
                result = draft_reply(store.unlock(ticket["message"]), owner, self.shipments, self.knowledge)
            reason = result.reason
            if result.ai_category:
                generated = self.drafter.draft(result.ai_category)
                if result.customer_summary:
                    generated = replace(
                        generated,
                        text=(
                            f"{generated.text.rstrip('.!?')}. {result.customer_summary} "
                            "Our operations team can review any further details with you through your verified channel."
                        ),
                    )
                usage = generated
        except DraftGenerationError as error:
            reason = str(error)
            usage = error.usage
        except (ArithmeticError, ValueError, RuntimeError):
            result = None
            reason = "The analysis could not be completed. Review the source records before replying."
        with store.open(write=True) as db:
            link = db.execute("SELECT party FROM links WHERE chat_key=?", (ticket["chat_key"],)).fetchone()
            if usage:
                db.execute("""INSERT INTO ai_usage(
                    moment,model,prompt_version,input_tokens,output_tokens,
                    input_price_usd_per_million,output_price_usd_per_million,input_cost_usd,output_cost_usd
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (now(), usage.model, PROMPT_VERSION, usage.input_tokens, usage.output_tokens,
                     str(usage.input_price), str(usage.output_price),
                     str(usage.input_cost), str(usage.output_cost)))
            if (link["party"] if link else None) != owner:
                return True
            reviewer = db.execute("""SELECT u.id, COUNT(t.id) AS open_count FROM users u
                LEFT JOIN tickets t ON t.reviewer=u.id AND t.status IN ('New','Pending review','Manual reply needed')
                WHERE u.role='operations' AND u.enabled=1 GROUP BY u.id ORDER BY open_count, u.id LIMIT 1""").fetchone()
            if not reviewer:
                reviewer = db.execute("SELECT id FROM users WHERE role='supervisor' AND enabled=1 ORDER BY id LIMIT 1").fetchone()
            at = now()
            draft = generated.text if generated else None
            status = "Pending review" if draft else "Manual reply needed"
            changed = db.execute("""UPDATE tickets SET status=?,pending=?,updated=?,reviewer=COALESCE(reviewer,?),party=?,job=?,intent=?,reason=?,draft=?,evidence=?,ai_generated=?,rev=rev+1
                WHERE id=? AND status='New'""",
                (status, at if draft else None, at, reviewer["id"] if reviewer else None, owner if result and result.job else None,
                 result.job if result else None, result.intent if result else "manual", reason, store.lock(draft),
                 store.lock(json.dumps(result.citations)) if result else None, int(bool(generated)), ticket["id"]))
            if changed.rowcount:
                audit(db, None, "draft_generated" if draft else "manual_required", ticket["id"], result.version if result else None)
        return True

    def telegram_request(self, method, body):
        # The token is never included in application logs.
        response = self.telegram.post(f"{config.BOT_BASE}/bot{config.TOKEN}/{method}", json=body)
        if response.status_code == 429:
            return "rate_limited", None
        if response.status_code >= 500:
            return "uncertain", None
        if response.status_code >= 400 or response.is_redirect:
            return "rejected", None
        data = response.json()
        if data.get("ok") is True:
            return "ok", data.get("result")
        return "rejected", None

    def poll(self):
        if not config.bot_enabled() or now() < self.poll_after:
            return
        with self.store.open(write=True) as db:
            source_key = self.store.chat_key(f"{config.BOT_BASE}\x00{config.TOKEN}")
            source = db.execute("SELECT value FROM settings WHERE key='telegram_source'").fetchone()
            if not source or source[0] != source_key:
                db.execute("DELETE FROM settings WHERE key IN ('telegram_offset','telegram_last_update')")
                db.execute("""INSERT INTO settings VALUES ('telegram_source',?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (source_key,))
            row = db.execute("SELECT value FROM settings WHERE key='telegram_offset'").fetchone()
            last = db.execute("SELECT value FROM settings WHERE key='telegram_last_update'").fetchone()
            # Telegram can select a new update ID sequence after a week of inactivity.
            if row and (not last or now() - float(last[0]) >= 6 * 86400):
                db.execute("DELETE FROM settings WHERE key='telegram_offset'")
                row = None
        result, updates = self.telegram_request("getUpdates", {
            "offset": int(row[0]) if row else 0, "limit": 25, "timeout": 0, "allowed_updates": ["message"]})
        if result == "ok" and isinstance(updates, list):
            valid = [u for u in updates if isinstance(u, dict) and type(u.get("update_id")) is int]
            self.ingest(sorted(valid, key=lambda u: u["update_id"]))
            self.bot_state = "connected"
        else:
            self.bot_state = "unavailable"
            if result == "rate_limited":
                self.poll_after = now() + 45

    def next_delivery(self):
        if not config.bot_enabled():
            return False
        store = self.store
        with store.open(write=True) as db:
            at = now()
            query = """SELECT * FROM tickets WHERE status='Approved'
                AND (sending_at IS NULL OR sending_at<?)"""
            params = [at - 45]
            if config.personal_telegram_test():
                query += " AND chat_key=?"
                params.append(store.chat_key(config.TELEGRAM_TEST_CHAT_ID))
            query += " ORDER BY approved_at LIMIT 1"
            ticket = db.execute(query, params).fetchone()
            if not ticket:
                return False
            tid = ticket["id"]
            db.execute("UPDATE tickets SET status='Sending',sending_at=?,updated=?,rev=rev+1 WHERE id=?", (at, at, tid))
        with store.open(write=True) as db:
            row = db.execute("SELECT * FROM tickets WHERE id=? AND status='Sending'", (tid,)).fetchone()
            if not row:
                return True
            person = db.execute("SELECT role,enabled FROM users WHERE id=?", (row["approver"],)).fetchone()
            link = db.execute("SELECT party FROM links WHERE chat_key=?", (row["chat_key"],)).fetchone()
            job = self.shipments.jobs.get(row["job"])
            text = store.unlock(row["approved"])
            test_chat_allowed = (
                not config.personal_telegram_test()
                or store.unlock(row["chat"]) == config.TELEGRAM_TEST_CHAT_ID
            )
            can_send = (test_chat_allowed and person and person["enabled"] and person["role"] in {"supervisor", "operations"} and
                        ((job and link and job.owner and job.owner == row["party"] == link["party"]) or
                         (not row["job"] and text == GENERIC_REPLY)))
            if config.overseas_demo():
                can_send = can_send and bool(job and job.job == "EX269999" and job.owner == "DEMO_ONLY") and text == SECURE_NOTICE
            if not can_send or not text:
                db.execute("""UPDATE tickets SET status='Manual reply needed',reason=?,approved=NULL,approved_at=NULL,
                    approver=NULL,sending_at=NULL,updated=?,rev=rev+1 WHERE id=?""",
                    ("Authorisation changed before delivery. Verify the recipient and review again.", now(), tid))
                audit(db, None, "delivery_blocked", tid)
                return True
            try:
                outcome, _ = self.telegram_request("sendMessage", {"chat_id": int(store.unlock(row["chat"])), "text": text,
                                                                  "link_preview_options": {"is_disabled": True}})
            except (httpx.HTTPError, ValueError, TypeError):
                outcome = "uncertain"
            status = {"ok": "Sent", "rate_limited": "Approved", "rejected": "Delivery failed",
                      "uncertain": "Delivery uncertain"}[outcome]
            db.execute("UPDATE tickets SET status=?,sent_at=?,updated=?,rev=rev+1 WHERE id=?",
                       (status, now() if status == "Sent" else None, now(), tid))
            audit(db, None, f"delivery_{outcome}", tid)
        return True

    def remind(self):
        if not config.local_host(config.SMTP_HOST):
            return False
        store = self.store
        with store.open(write=True) as db:
            ticket = db.execute("""SELECT * FROM tickets WHERE status='Pending review' AND pending<?
                AND (reminder IS NULL OR (reminder='retry' AND reminder_at<?)) ORDER BY pending LIMIT 1""",
                (now() - config.REVIEW_MINUTES * 60, now() - 60)).fetchone()
            if not ticket:
                return False
            contacts = db.execute("""SELECT email FROM users WHERE enabled=1 AND
                (role='supervisor' OR (id=? AND role='operations'))""", (ticket["reviewer"],)).fetchall()
            emails = list(dict.fromkeys(store.unlock(contact["email"]) for contact in contacts))
            if not emails:
                return False
            db.execute("UPDATE tickets SET reminder='sending',reminder_at=? WHERE id=?", (now(), ticket["id"]))
        email = EmailMessage()
        email["From"] = "workflow@example.invalid"
        email["To"] = ", ".join(emails)
        email["Subject"] = "Draft review is overdue"
        email["Message-ID"] = f"<review-{ticket['id']}@example.invalid>"
        email.set_content(f"Sign in to review the overdue draft.\n{config.PUBLIC_URL}/ticket/{ticket['id']}\n")
        outcome = "sent"
        smtp = None
        try:
            smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=4)
        except (OSError, smtplib.SMTPException):
            outcome = "retry"
        if smtp:
            try:
                failed = smtp.send_message(email)
                if failed:
                    outcome = "uncertain"
            except (OSError, smtplib.SMTPException):
                outcome = "uncertain"
            finally:
                smtp.close()
        with store.open(write=True) as db:
            db.execute("UPDATE tickets SET reminder=? WHERE id=?", (outcome, ticket["id"]))
            audit(db, None, "reminder_" + outcome, ticket["id"])
        return True

    def loop(self):
        retain_after = 0
        while not self.stop.is_set():
            try:
                with self.store.open(write=True) as db:
                    cutoff = now() - 90
                    for state, column, event in (("Sending", "sending_at", "delivery_interrupted"),
                                                  ("sending", "reminder_at", "reminder_interrupted")):
                        field = "status" if state == "Sending" else "reminder"
                        for item in db.execute(f"SELECT id FROM tickets WHERE {field}=? AND {column}<?", (state, cutoff)):
                            audit(db, None, event, item["id"])
                    db.execute("UPDATE tickets SET status='Delivery uncertain',rev=rev+1 WHERE status='Sending' AND sending_at<?", (cutoff,))
                    db.execute("UPDATE tickets SET reminder='uncertain' WHERE reminder='sending' AND reminder_at<?", (cutoff,))
                self.poll()
            except (httpx.HTTPError, sqlite3.Error, ValueError, TypeError):
                # Existing tickets remain usable while intake is offline.
                self.bot_state = "unavailable" if config.bot_enabled() else "disabled"
            try:
                for _ in range(12):
                    if self.stop.is_set() or not self.next_draft():
                        break
                self.next_delivery()
                self.remind()
                if now() > retain_after:
                    self.store.retention()
                    retain_after = now() + 3600
            except (OSError, RuntimeError, sqlite3.Error):
                self.stop.wait(3)
            self.stop.wait(2)


def role_can_approve(user, ticket):
    return user["role"] == "supervisor" or (user["role"] == "operations" and ticket["reviewer"] == user["id"])
