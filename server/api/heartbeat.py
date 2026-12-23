import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lib.core import current_user_id, db, send_json  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        user_id = current_user_id(self)
        if user_id is None:
            return send_json(self, 401, {"error": "Zaloguj się ponownie."})
        conn = db()
        try:
            conn.execute("UPDATE users SET last_seen = now() WHERE id = %s", (user_id,))
        finally:
            conn.close()
        send_json(self, 200, {"ok": True})
