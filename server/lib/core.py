"""Wspólne funkcje dla endpointów ExoLauncher API (Vercel Python)."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

import psycopg

DATABASE_URL = os.environ.get("DATABASE_URL", "")
AUTH_SECRET = os.environ.get("AUTH_SECRET", "")
TOKEN_TTL_S = 30 * 24 * 3600
ONLINE_WINDOW_S = 90

NICK_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id SERIAL PRIMARY KEY,
  nick TEXT NOT NULL,
  nick_lower TEXT NOT NULL UNIQUE,
  pass_hash TEXT NOT NULL,
  last_seen TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS friendships (
  requester INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  addressee INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  accepted BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (requester, addressee)
);
"""

_schema_ready = False


def db():
    """Połączenie z bazą; tworzy tabele raz na zimny start funkcji."""
    global _schema_ready
    conn = psycopg.connect(DATABASE_URL, autocommit=True)
    if not _schema_ready:
        conn.execute(SCHEMA)
        _schema_ready = True
    return conn


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return salt.hex() + "$" + dk.hex()


def verify_password(password, stored):
    try:
        salt_hex, dk_hex = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(dk.hex(), dk_hex)


def _sign(payload):
    return hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_token(user_id):
    exp = int(time.time()) + TOKEN_TTL_S
    payload = base64.urlsafe_b64encode(f"{user_id}:{exp}".encode()).decode().rstrip("=")
    return payload + "." + _sign(payload)


def read_token(token):
    """Zwraca id użytkownika albo None, gdy token jest zły lub wygasł."""
    try:
        payload, sig = token.split(".")
    except (ValueError, AttributeError):
        return None
    if not hmac.compare_digest(_sign(payload), sig):
        return None
    padded = payload + "=" * (-len(payload) % 4)
    try:
        user_id, exp = base64.urlsafe_b64decode(padded).decode().split(":")
    except Exception:
        return None
    if int(exp) < time.time():
        return None
    return int(user_id)


def send_json(handler, status, obj):
    body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def read_json(handler):
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    try:
        return json.loads(handler.rfile.read(length) or b"{}")
    except json.JSONDecodeError:
        return None


def current_user_id(handler):
    auth = handler.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return read_token(auth[len("Bearer "):].strip())
