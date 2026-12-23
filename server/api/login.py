import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lib.core import db, make_token, read_json, send_json, verify_password  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        data = read_json(self)
        if data is None:
            return send_json(self, 400, {"error": "Nieprawidłowe dane."})
        nick = str(data.get("nick", "")).strip()
        password = str(data.get("password", ""))
        conn = db()
        try:
            row = conn.execute(
                "SELECT id, nick, pass_hash FROM users WHERE nick_lower = %s",
                (nick.lower(),)).fetchone()
        finally:
            conn.close()
        if row is None or not verify_password(password, row[2]):
            return send_json(self, 401, {"error": "Zły nick lub hasło."})
        send_json(self, 200, {"token": make_token(row[0]), "nick": row[1]})
