import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lib.core import NICK_RE, db, hash_password, make_token, read_json, send_json  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        data = read_json(self)
        if data is None:
            return send_json(self, 400, {"error": "Nieprawidłowe dane."})
        nick = str(data.get("nick", "")).strip()
        password = str(data.get("password", ""))
        if not NICK_RE.match(nick):
            return send_json(self, 400, {"error": "Nick: 3-16 znaków, litery, cyfry lub _."})
        if len(password) < 8:
            return send_json(self, 400, {"error": "Hasło musi mieć co najmniej 8 znaków."})
        conn = db()
        try:
            row = conn.execute(
                "INSERT INTO users (nick, nick_lower, pass_hash) VALUES (%s, %s, %s) "
                "ON CONFLICT (nick_lower) DO NOTHING RETURNING id",
                (nick, nick.lower(), hash_password(password))).fetchone()
        finally:
            conn.close()
        if row is None:
            return send_json(self, 409, {"error": "Ten nick jest już zajęty."})
        send_json(self, 200, {"token": make_token(row[0]), "nick": nick})
