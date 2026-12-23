import os
import sys
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lib.core import ONLINE_WINDOW_S, current_user_id, db, read_json, send_json  # noqa: E402


def _user_id_by_nick(conn, nick):
    row = conn.execute("SELECT id FROM users WHERE nick_lower = %s", (nick.lower(),)).fetchone()
    return row[0] if row else None


class handler(BaseHTTPRequestHandler):
    def _auth(self):
        user_id = current_user_id(self)
        if user_id is None:
            send_json(self, 401, {"error": "Zaloguj się ponownie."})
        return user_id

    def do_GET(self):
        """Lista znajomych, zaproszenia przychodzące i status online."""
        user_id = self._auth()
        if user_id is None:
            return
        conn = db()
        try:
            rows = conn.execute(
                """
                SELECT u.nick, f.accepted, f.requester = %(me)s AS outgoing,
                       (u.last_seen IS NOT NULL
                        AND u.last_seen > now() - make_interval(secs => %(win)s)) AS online
                FROM friendships f
                JOIN users u ON u.id = CASE WHEN f.requester = %(me)s
                                            THEN f.addressee ELSE f.requester END
                WHERE f.requester = %(me)s OR f.addressee = %(me)s
                ORDER BY u.nick_lower
                """,
                {"me": user_id, "win": ONLINE_WINDOW_S}).fetchall()
        finally:
            conn.close()
        friends, incoming, outgoing = [], [], []
        for nick, accepted, is_outgoing, online in rows:
            if accepted:
                friends.append({"nick": nick, "online": bool(online)})
            elif is_outgoing:
                outgoing.append({"nick": nick})
            else:
                incoming.append({"nick": nick})
        send_json(self, 200, {"friends": friends, "incoming": incoming, "outgoing": outgoing})

    def do_POST(self):
        """Akcje: request (wyślij zaproszenie), accept (przyjmij), remove (usuń / odrzuć)."""
        user_id = self._auth()
        if user_id is None:
            return
        data = read_json(self)
        if data is None:
            return send_json(self, 400, {"error": "Nieprawidłowe dane."})
        action = data.get("action")
        nick = str(data.get("nick", "")).strip()
        conn = db()
        try:
            other = _user_id_by_nick(conn, nick)
            if other is None:
                return send_json(self, 404, {"error": "Nie ma takiego użytkownika."})
            if other == user_id:
                return send_json(self, 400, {"error": "Nie możesz dodać samego siebie."})
            if action == "request":
                conn.execute(
                    "INSERT INTO friendships (requester, addressee) VALUES (%s, %s) "
                    "ON CONFLICT DO NOTHING", (user_id, other))
                return send_json(self, 200, {"ok": True})
            if action == "accept":
                cur = conn.execute(
                    "UPDATE friendships SET accepted = TRUE "
                    "WHERE requester = %s AND addressee = %s AND accepted = FALSE",
                    (other, user_id))
                if cur.rowcount == 0:
                    return send_json(self, 404, {"error": "Brak zaproszenia od tego gracza."})
                return send_json(self, 200, {"ok": True})
            if action == "remove":
                conn.execute(
                    "DELETE FROM friendships WHERE (requester = %s AND addressee = %s) "
                    "OR (requester = %s AND addressee = %s)",
                    (user_id, other, other, user_id))
                return send_json(self, 200, {"ok": True})
        finally:
            conn.close()
        send_json(self, 400, {"error": "Nieznana akcja."})
