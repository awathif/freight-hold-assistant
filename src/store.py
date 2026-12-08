import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

from cryptography.fernet import Fernet

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, credential TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','operations','supervisor')),
 email BLOB NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
 token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 csrf TEXT NOT NULL, expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS links (
 chat_key TEXT PRIMARY KEY, party TEXT NOT NULL, changed_at REAL NOT NULL,
 changed_by INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (
 id TEXT PRIMARY KEY, update_id INTEGER UNIQUE NOT NULL, status TEXT NOT NULL,
 created REAL NOT NULL, pending REAL, updated REAL NOT NULL, reviewer INTEGER REFERENCES users(id),
 chat_key TEXT NOT NULL, chat BLOB NOT NULL, message BLOB, party TEXT, job TEXT, intent TEXT,
 reason TEXT, draft BLOB, approved BLOB, approver INTEGER REFERENCES users(id), approved_at REAL,
 sent_at REAL, reminder TEXT, reminder_at REAL, sending_at REAL, evidence BLOB,
 rev INTEGER NOT NULL DEFAULT 0, ai_generated INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, moment REAL NOT NULL, actor INTEGER REFERENCES users(id),
 event TEXT NOT NULL, ticket TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS reply_revisions (
 ticket TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE, moment REAL NOT NULL,
 actor INTEGER NOT NULL REFERENCES users(id), original BLOB, approved BLOB NOT NULL,
 PRIMARY KEY (ticket,moment)
);
CREATE TABLE IF NOT EXISTS procedures (
 code TEXT PRIMARY KEY, version INTEGER NOT NULL, filename TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_usage (
 id INTEGER PRIMARY KEY, moment REAL NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL,
 input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
 input_price_usd_per_million TEXT NOT NULL, output_price_usd_per_million TEXT NOT NULL,
 input_cost_usd TEXT NOT NULL, output_cost_usd TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tickets_queue ON tickets(status, pending, reviewer);
CREATE INDEX IF NOT EXISTS sessions_expires ON sessions(expires);
CREATE INDEX IF NOT EXISTS ai_usage_moment ON ai_usage(moment);
"""


def now():
    return time.time()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    return f"{salt}:{derived.hex()}"


DUMMY_CREDENTIAL = password_hash("non-account dummy password")


def verify_password(password, credential):
    salt = credential.split(":", 1)[0]
    return len(password) <= 200 and secrets.compare_digest(password_hash(password, salt), credential)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path = self.directory / "data.key"
        db_path = self.directory / "workflow.sqlite3"
        if not key_path.exists():
            if db_path.exists():
                raise RuntimeError("Encryption key missing for the existing workflow store")
            fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as key:
                key.write(Fernet.generate_key())
        key = key_path.read_bytes()
        self.cipher = Fernet(key)
        self.identity_key = hashlib.sha256(key + b"/identity/v1").digest()
        self.db_path = db_path
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tickets)")}
            if "ai_generated" not in columns:
                db.execute("ALTER TABLE tickets ADD COLUMN ai_generated INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def open(self, write=False):
        db = sqlite3.connect(self.db_path, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def lock(self, text):
        return self.cipher.encrypt(text.encode()) if text is not None else None

    def unlock(self, value):
        return self.cipher.decrypt(value).decode() if value is not None else None

    def chat_key(self, chat):
        return hashlib.blake2b(str(chat).encode(), key=self.identity_key, digest_size=24).hexdigest()

    @staticmethod
    def token_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def user(self, token):
        if not token or len(token) > 100:
            return None
        with self.open() as db:
            return db.execute("""SELECT u.id,u.name,u.role,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id
              WHERE s.token=? AND s.expires>? AND u.enabled=1""", (self.token_hash(token), now())).fetchone()

    def login(self, name, password):
        with self.open() as db:
            user = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
        credential = user["credential"] if user else DUMMY_CREDENTIAL
        if not verify_password(password, credential) or not user or not user["enabled"]:
            return None
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(25)
        with self.open(write=True) as db:
            if not db.execute("SELECT 1 FROM users WHERE id=? AND enabled=1 AND credential=?",
                              (user["id"], credential)).fetchone():
                return None
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (self.token_hash(token), user["id"], csrf,
                                                                  now() + config.SESSION_HOURS * 3600))
            audit(db, user["id"], "sign_in")
        return token

    def add_user(self, username, password, role, email, actor=None, bootstrap=False):
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", username) or not 12 <= len(password) <= 200:
            raise ValueError("Use a 3–40 character username and a password of at least 12 characters.")
        if role not in {"admin", "operations", "supervisor"} or not re.fullmatch(r"[^@\s]{1,80}@[^@\s]{1,100}\.[^@\s]{2,30}", email):
            raise ValueError("Choose a role and enter a valid staff email address.")
        encrypted = self.lock(email)
        credential = password_hash(password)
        with self.open(write=True) as db:
            if bootstrap and db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("A staff account already exists. Use the administration screen.")
            try:
                uid = db.execute("INSERT INTO users(name,credential,role,email) VALUES (?,?,?,?)",
                                 (username, credential, role, encrypted)).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError("That username already exists.") from None
            audit(db, actor, "user_added", detail=f"account {uid}: {role}")
        return uid

    def retention(self):
        cutoff = now() - config.RETENTION_DAYS * 86400
        with self.open(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires<?", (now(),))
            # Keep open work and any delivery reconciliation record.
            db.execute("""DELETE FROM tickets WHERE updated<? AND status IN
                ('Sent','Closed','Rejected','Delivery failed')""", (cutoff,))
            db.execute("DELETE FROM audit WHERE moment<?", (now() - 365 * 86_400,))


def audit(db, actor, event, ticket=None, detail=None):
    db.execute("INSERT INTO audit(moment,actor,event,ticket,detail) VALUES (?,?,?,?,?)",
               (now(), actor, event, ticket, detail))


def visibility(user, alias="t"):
    if user["role"] == "supervisor":
        return "1 = 1", []
    if user["role"] == "operations":
        return f"{alias}.reviewer = ?", [user["id"]]
    return "1 = 0", []


def select_ticket(db, ticket, user):
    where, params = visibility(user)
    return db.execute(f"SELECT t.*,u.name AS reviewer_name,a.name AS approver_name FROM tickets t "
                      f"LEFT JOIN users u ON t.reviewer=u.id LEFT JOIN users a ON t.approver=a.id "
                      f"WHERE t.id=? AND {where}", [ticket, *params]).fetchone()
