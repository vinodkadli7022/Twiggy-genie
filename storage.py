"""Transactions own the cart, checkout token and resulting order together."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv

from catalog import ROOT, OrderLimits, Profile

load_dotenv(ROOT / ".env")
DB = Path(os.environ.get("TWIGGY_DB", ROOT / "var" / "twiggy.sqlite3"))
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, email TEXT UNIQUE, password TEXT, profile TEXT NOT NULL,
 cart TEXT NOT NULL DEFAULT '{}', confirmation TEXT, dialogue TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 receipt TEXT NOT NULL, created REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, created DESC);
CREATE TABLE IF NOT EXISTS chat_views (
 user_id INTEGER NOT NULL REFERENCES users(id), view_id TEXT NOT NULL, dialogue TEXT NOT NULL,
 PRIMARY KEY(user_id, view_id));
CREATE TABLE IF NOT EXISTS cart_limits (
 user_id INTEGER PRIMARY KEY REFERENCES users(id), rules TEXT NOT NULL);
"""


def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with transaction() as db:
        old_checkout = not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='cart_limits'"
        ).fetchone()
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        # Upgrade carts written by the earlier, account-wide dialogue controller.
        if old_checkout:
            for row in db.execute("SELECT id,dialogue FROM users WHERE cart!='{}'"):
                rules = OrderLimits.model_validate(
                    json.loads(row["dialogue"]).get("constraints", {})
                )
                if rules != OrderLimits():
                    db.execute(
                        "INSERT INTO cart_limits VALUES(?,?)",
                        (row["id"], rules.model_dump_json()),
                    )


@contextmanager
def transaction():
    db = sqlite3.connect(DB, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt):
    return hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=2**15,
        r=8,
        p=1,
        maxmem=64 * 1024**2,
    ).hex()


def issue(db, uid):
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions VALUES(?,?,?)",
        (digest(token), uid, time.time() + 30 * 86400),
    )
    return token


def create(profile: Profile, email=None, password=None, guest_token=None):
    secret = None
    if password is not None:
        salt = secrets.token_hex(16)
        secret = salt + "." + password_hash(password, salt)
    with transaction() as db:
        try:
            guest = None
            if guest_token and email:
                guest = db.execute(
                    "SELECT users.id FROM users JOIN sessions ON sessions.user_id=users.id "
                    "WHERE sessions.digest=? AND expires>? AND users.email IS NULL",
                    (digest(guest_token), time.time()),
                ).fetchone()
            if guest:
                uid = guest["id"]
                db.execute(
                    "UPDATE users SET email=?,password=?,confirmation=NULL,dialogue='{}' WHERE id=?",
                    (email, secret, uid),
                )
                db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            else:
                uid = db.execute(
                    "INSERT INTO users(email,password,profile) VALUES(?,?,?)",
                    (email, secret, profile.model_dump_json()),
                ).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError("This email is already registered.") from None
        return issue(db, uid)


def login(email, password):
    with transaction() as db:
        user = db.execute(
            "SELECT id,password FROM users WHERE email=?", (email,)
        ).fetchone()
    encoded = user["password"] if user else "00" * 16 + "." + "00" * 64
    salt, expected = encoded.split(".")
    if not hmac.compare_digest(password_hash(password, salt), expected) or not user:
        raise ValueError("Email or password is incorrect.")
    with transaction() as db:
        return issue(db, user["id"])


def identity(token):
    with transaction() as db:
        row = db.execute(
            "SELECT user_id FROM sessions WHERE digest=? AND expires>?",
            (digest(token), time.time()),
        ).fetchone()
    return row[0] if row else None


def user(db, uid):
    return db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


def read_user(uid):
    with transaction() as db:
        return dict(user(db, uid))


def read_dialogue(uid, view_id):
    with transaction() as db:
        if view_id is None:
            return json.loads(user(db, uid)["dialogue"])
        row = db.execute(
            "SELECT dialogue FROM chat_views WHERE user_id=? AND view_id=?",
            (uid, view_id),
        ).fetchone()
        return json.loads(row[0]) if row else {}


def save_dialogue(uid, state, view_id=None):
    with transaction() as db:
        if view_id is None:
            db.execute(
                "UPDATE users SET dialogue=? WHERE id=?", (json.dumps(state), uid)
            )
        else:
            db.execute(
                "INSERT INTO chat_views VALUES(?,?,?) ON CONFLICT(user_id,view_id) DO UPDATE SET dialogue=excluded.dialogue",
                (uid, view_id, json.dumps(state)),
            )


def withdraw_preview(uid, cid):
    with transaction() as db:
        db.execute(
            "UPDATE users SET confirmation=NULL WHERE id=? AND json_extract(confirmation,'$.id')=?",
            (uid, cid),
        )


def cart_limits(db, uid):
    row = db.execute("SELECT rules FROM cart_limits WHERE user_id=?", (uid,)).fetchone()
    return OrderLimits.model_validate_json(row[0]) if row else OrderLimits()


def tighten_limits(uid, requested):
    with transaction() as db:
        previous = cart_limits(db, uid)
        merged = previous.intersect(requested)
        if merged != previous:
            db.execute(
                "INSERT INTO cart_limits VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET rules=excluded.rules",
                (uid, merged.model_dump_json()),
            )
            db.execute("UPDATE users SET confirmation=NULL WHERE id=?", (uid,))
        return merged


def clear_cart_context(db, uid):
    db.execute("DELETE FROM cart_limits WHERE user_id=?", (uid,))
    db.execute("DELETE FROM chat_views WHERE user_id=?", (uid,))
    db.execute("UPDATE users SET dialogue='{}',confirmation=NULL WHERE id=?", (uid,))
