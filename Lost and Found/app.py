"""HTTP server and REST API for the Lost & Found Portal.

Zero-dependency Python 3 server using http.server + sqlite3.
Run directly with:
    python app.py
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import sqlite3
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from db import DEFAULT_DB_PATH, get_connection, hash_password, init_db, reset_demo_data, verify_password
from matching import refresh_matches_for_item

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

# In-memory session token store: token -> user_id
SESSIONS: dict[str, int] = {}
SESSION_COOKIE = "lf_session"


class PortalApp:
    """Encapsulates database path and request handlers for clean testing."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        init_db(self.db_path, seed=True)


def make_handler(app: PortalApp):
    """Create a RequestHandler class bound to a PortalApp instance."""

    class RequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            # Keep server output concise unless debugging
            if os.environ.get("LF_QUIET") != "1":
                super().log_message(format, *args)

        # ---- Helpers ----
        def _send_json(self, status: int, payload: dict | list, extra_headers: list[tuple[str, str]] | None = None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers:
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, filepath: str) -> None:
            if not os.path.isfile(filepath):
                self._send_json(404, {"error": "Not found"})
                return
            ctype, _ = mimetypes.guess_type(filepath)
            if not ctype:
                ctype = "application/octet-stream"
            with open(filepath, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text/") or ctype == "application/javascript" else ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {}

        def _get_session_token(self) -> str | None:
            raw_cookie = self.headers.get("Cookie", "")
            if not raw_cookie:
                return None
            c = cookies.SimpleCookie()
            try:
                c.load(raw_cookie)
            except cookies.CookieError:
                return None
            morsel = c.get(SESSION_COOKIE)
            return morsel.value if morsel else None

        def _current_user(self, conn: sqlite3.Connection) -> dict | None:
            token = self._get_session_token()
            if not token:
                return None
            user_id = SESSIONS.get(token)
            if not user_id:
                return None
            row = conn.execute(
                "SELECT id, name, email, role, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

        def _require_user(self, conn: sqlite3.Connection) -> dict | None:
            user = self._current_user(conn)
            if not user:
                self._send_json(401, {"error": "Authentication required. Please sign in first."})
                return None
            return user

        def _set_session_header(self, user_id: int) -> tuple[str, str]:
            token = secrets.token_urlsafe(24)
            SESSIONS[token] = user_id
            return ("Set-Cookie", f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax")

        def _clear_session_header(self) -> tuple[str, str]:
            token = self._get_session_token()
            if token and token in SESSIONS:
                SESSIONS.pop(token, None)
            return ("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; Max-Age=0; SameSite=Lax")

        # ---- Routing ----
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path.startswith("/api/"):
                self._handle_api_get(path, query)
                return

            # Static files
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            safe_path = os.path.normpath(os.path.join(STATIC_DIR, rel))
            if not safe_path.startswith(os.path.normpath(STATIC_DIR)):
                self._send_json(403, {"error": "Forbidden"})
                return
            if not os.path.exists(safe_path):
                safe_path = os.path.join(STATIC_DIR, "index.html")
            self._send_file(safe_path)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if not path.startswith("/api/"):
                self._send_json(404, {"error": "Not found"})
                return
            self._handle_api_post(path)

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            m = re.fullmatch(r"/api/items/(\d+)", path)
            if not m:
                self._send_json(404, {"error": "Not found"})
                return
            item_id = int(m.group(1))
            with get_connection(app.db_path) as conn:
                user = self._require_user(conn)
                if not user:
                    return
                item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
                if not item:
                    self._send_json(404, {"error": "Item not found"})
                    return
                if user["role"] != "admin" and item["user_id"] != user["id"]:
                    self._send_json(403, {"error": "You can only delete your own reports."})
                    return
                if item["status"] == "returned" and user["role"] != "admin":
                    self._send_json(400, {"error": "Returned items cannot be deleted by users."})
                    return
                conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
                conn.commit()
            self._send_json(200, {"deleted": item_id})

        # ---- API GET ----
        def _handle_api_get(self, path: str, query: dict[str, list[str]]) -> None:
            with get_connection(app.db_path) as conn:
                user = self._current_user(conn)

                if path == "/api/health":
                    self._send_json(200, {"status": "ok", "tables": ["users", "items", "matches", "claims"]})
                    return

                if path == "/api/auth/me":
                    self._send_json(200, {"user": user})
                    return

                if path == "/api/stats":
                    stats = {
                        "total_items": conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
                        "open_lost": conn.execute("SELECT COUNT(*) FROM items WHERE report_type = 'lost' AND status != 'returned'").fetchone()[0],
                        "open_found": conn.execute("SELECT COUNT(*) FROM items WHERE report_type = 'found' AND status != 'returned'").fetchone()[0],
                        "suggested_matches": conn.execute("SELECT COUNT(*) FROM matches WHERE status = 'suggested'").fetchone()[0],
                        "confirmed_matches": conn.execute("SELECT COUNT(*) FROM matches WHERE status = 'confirmed'").fetchone()[0],
                        "pending_claims": conn.execute("SELECT COUNT(*) FROM claims WHERE status = 'pending'").fetchone()[0],
                        "approved_claims": conn.execute("SELECT COUNT(*) FROM claims WHERE status = 'approved'").fetchone()[0],
                        "returned_items": conn.execute("SELECT COUNT(*) FROM items WHERE status = 'returned'").fetchone()[0],
                        "users_count": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                    }
                    self._send_json(200, stats)
                    return

                if path == "/api/items":
                    sql = """
                        SELECT i.*, u.name AS reporter_name, u.email AS reporter_email
                        FROM items i
                        JOIN users u ON u.id = i.user_id
                        WHERE 1=1
                    """
                    params: list = []
                    report_type = (query.get("type") or [""])[0].strip().lower()
                    category = (query.get("category") or [""])[0].strip()
                    status = (query.get("status") or [""])[0].strip().lower()
                    q = (query.get("q") or [""])[0].strip().lower()

                    if report_type in ("lost", "found"):
                        sql += " AND i.report_type = ?"
                        params.append(report_type)
                    if category and category.lower() != "all":
                        sql += " AND LOWER(i.category) = LOWER(?)"
                        params.append(category)
                    if status and status != "all":
                        sql += " AND i.status = ?"
                        params.append(status)
                    if q:
                        sql += " AND (LOWER(i.title) LIKE ? OR LOWER(i.description) LIKE ? OR LOWER(i.location) LIKE ?)"
                        like_q = f"%{q}%"
                        params.extend([like_q, like_q, like_q])

                    sql += " ORDER BY i.id DESC"
                    rows = conn.execute(sql, params).fetchall()
                    items_out = []
                    for row in rows:
                        d = dict(row)
                        # Protect secret verification details on found items from non-owners/non-admins
                        can_see_secret = bool(user and (user["role"] == "admin" or user["id"] == d["user_id"]))
                        if d["report_type"] == "found" and not can_see_secret:
                            d["secret_detail"] = ""
                            d["has_secret_detail"] = bool(row["secret_detail"])
                        else:
                            d["has_secret_detail"] = bool(row["secret_detail"])
                        items_out.append(d)
                    self._send_json(200, {"items": items_out})
                    return

                if path == "/api/matches":
                    rows = conn.execute(
                        """
                        SELECT
                            m.*,
                            l.title AS lost_title,
                            l.category AS lost_category,
                            l.description AS lost_description,
                            l.location AS lost_location,
                            l.item_date AS lost_date,
                            l.status AS lost_status,
                            l.user_id AS lost_user_id,
                            lu.name AS lost_reporter_name,
                            f.title AS found_title,
                            f.category AS found_category,
                            f.description AS found_description,
                            f.location AS found_location,
                            f.item_date AS found_date,
                            f.status AS found_status,
                            f.user_id AS found_user_id,
                            fu.name AS found_reporter_name
                        FROM matches m
                        JOIN items l ON l.id = m.lost_item_id
                        JOIN users lu ON lu.id = l.user_id
                        JOIN items f ON f.id = m.found_item_id
                        JOIN users fu ON fu.id = f.user_id
                        ORDER BY
                            CASE m.status WHEN 'suggested' THEN 0 WHEN 'confirmed' THEN 1 ELSE 2 END,
                            m.score DESC,
                            m.id DESC
                        """
                    ).fetchall()
                    self._send_json(200, {"matches": [dict(r) for r in rows]})
                    return

                if path == "/api/claims":
                    if not user:
                        self._send_json(200, {"claims": []})
                        return

                    base_sql = """
                        SELECT
                            c.*,
                            i.title AS item_title,
                            i.category AS item_category,
                            i.location AS item_location,
                            i.item_date AS item_date,
                            i.description AS item_description,
                            i.secret_detail AS item_secret_detail,
                            i.status AS item_status,
                            i.user_id AS finder_id,
                            finder.name AS finder_name,
                            claimant.name AS claimant_name,
                            claimant.email AS claimant_email,
                            verifier.name AS verifier_name
                        FROM claims c
                        JOIN items i ON i.id = c.item_id
                        JOIN users finder ON finder.id = i.user_id
                        JOIN users claimant ON claimant.id = c.claimant_id
                        LEFT JOIN users verifier ON verifier.id = c.verified_by
                    """
                    if user["role"] == "admin":
                        rows = conn.execute(
                            base_sql + " ORDER BY CASE c.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, c.id DESC"
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            base_sql + " WHERE c.claimant_id = ? OR i.user_id = ? ORDER BY c.id DESC",
                            (user["id"], user["id"]),
                        ).fetchall()

                    claims_out = []
                    for row in rows:
                        d = dict(row)
                        # Only admin or the original finder sees the hidden secret_detail of the found item
                        if user["role"] != "admin" and user["id"] != d["finder_id"]:
                            d["item_secret_detail"] = ""
                        claims_out.append(d)
                    self._send_json(200, {"claims": claims_out})
                    return

                self._send_json(404, {"error": "Endpoint not found"})

        # ---- API POST ----
        def _handle_api_post(self, path: str) -> None:
            data = self._read_json()

            if path == "/api/auth/logout":
                self._send_json(200, {"ok": True}, [self._clear_session_header()])
                return

            if path == "/api/reset-demo":
                reset_demo_data(app.db_path)
                self._send_json(200, {"ok": True, "message": "Demo data reset cleanly."})
                return

            with get_connection(app.db_path) as conn:
                if path == "/api/auth/register":
                    name = (data.get("name") or "").strip()
                    email = (data.get("email") or "").strip().lower()
                    password = data.get("password") or ""
                    if not name or not email or len(password) < 4:
                        self._send_json(400, {"error": "Name, valid email, and password (min 4 chars) are required."})
                        return
                    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
                    if existing:
                        self._send_json(409, {"error": "An account with that email already exists."})
                        return
                    cur = conn.execute(
                        "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'user')",
                        (name, email, hash_password(password)),
                    )
                    conn.commit()
                    user_id = cur.lastrowid
                    user = dict(conn.execute("SELECT id, name, email, role, created_at FROM users WHERE id = ?", (user_id,)).fetchone())
                    self._send_json(201, {"user": user}, [self._set_session_header(user_id)])
                    return

                if path == "/api/auth/login":
                    email = (data.get("email") or "").strip().lower()
                    password = data.get("password") or ""
                    row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
                    if not row or not verify_password(password, row["password_hash"]):
                        self._send_json(401, {"error": "Invalid email or password."})
                        return
                    user = {k: row[k] for k in ("id", "name", "email", "role", "created_at")}
                    self._send_json(200, {"user": user}, [self._set_session_header(row["id"])])
                    return

                # All workflow mutations require a signed-in user
                user = self._require_user(conn)
                if not user:
                    return

                # Stage 1: Report Lost or Found Item
                if path == "/api/items":
                    report_type = (data.get("report_type") or "").strip().lower()
                    title = (data.get("title") or "").strip()
                    category = (data.get("category") or "").strip()
                    description = (data.get("description") or "").strip()
                    location = (data.get("location") or "").strip()
                    item_date = (data.get("item_date") or "").strip()
                    secret_detail = (data.get("secret_detail") or "").strip()

                    if report_type not in ("lost", "found"):
                        self._send_json(400, {"error": "report_type must be 'lost' or 'found'."})
                        return
                    if not all([title, category, description, location, item_date]):
                        self._send_json(400, {"error": "Title, category, description, location, and date are required."})
                        return

                    cur = conn.execute(
                        """
                        INSERT INTO items (
                            user_id, report_type, title, category, description,
                            location, item_date, secret_detail, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')
                        """,
                        (user["id"], report_type, title, category, description, location, item_date, secret_detail),
                    )
                    item_id = cur.lastrowid
                    new_matches = refresh_matches_for_item(conn, item_id)
                    conn.commit()
                    item = dict(conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone())
                    self._send_json(201, {"item": item, "matches_created": new_matches})
                    return

                # Stage 2: Manual match creation
                if path == "/api/matches/manual":
                    lost_id = data.get("lost_item_id")
                    found_id = data.get("found_item_id")
                    if not isinstance(lost_id, int) or not isinstance(found_id, int):
                        self._send_json(400, {"error": "lost_item_id and found_item_id integers are required."})
                        return
                    lost_item = conn.execute("SELECT * FROM items WHERE id = ? AND report_type = 'lost'", (lost_id,)).fetchone()
                    found_item = conn.execute("SELECT * FROM items WHERE id = ? AND report_type = 'found'", (found_id,)).fetchone()
                    if not lost_item or not found_item:
                        self._send_json(404, {"error": "Valid lost and found items are required."})
                        return
                    existing = conn.execute(
                        "SELECT * FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
                        (lost_id, found_id),
                    ).fetchone()
                    if existing:
                        conn.execute("UPDATE matches SET status = 'confirmed' WHERE id = ?", (existing["id"],))
                        match_id = existing["id"]
                    else:
                        cur = conn.execute(
                            """
                            INSERT INTO matches (lost_item_id, found_item_id, score, reason, status)
                            VALUES (?, ?, 100.0, 'Manually linked by user', 'confirmed')
                            """,
                            (lost_id, found_id),
                        )
                        match_id = cur.lastrowid
                    conn.execute("UPDATE items SET status = 'matched' WHERE id IN (?, ?) AND status = 'open'", (lost_id, found_id))
                    conn.commit()
                    match_row = dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
                    self._send_json(201, {"match": match_row})
                    return

                # Stage 2: Confirm or Dismiss suggested match
                m_match = re.fullmatch(r"/api/matches/(\d+)/status", path)
                if m_match:
                    match_id = int(m_match.group(1))
                    new_status = (data.get("status") or "").strip().lower()
                    if new_status not in ("confirmed", "dismissed"):
                        self._send_json(400, {"error": "Status must be 'confirmed' or 'dismissed'."})
                        return
                    match_row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
                    if not match_row:
                        self._send_json(404, {"error": "Match not found."})
                        return
                    conn.execute("UPDATE matches SET status = ? WHERE id = ?", (new_status, match_id))
                    if new_status == "confirmed":
                        conn.execute(
                            "UPDATE items SET status = 'matched' WHERE id IN (?, ?) AND status = 'open'",
                            (match_row["lost_item_id"], match_row["found_item_id"]),
                        )
                    conn.commit()
                    updated = dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
                    self._send_json(200, {"match": updated})
                    return

                # Stage 3: Submit Ownership Claim
                if path == "/api/claims":
                    item_id = data.get("item_id")
                    match_id = data.get("match_id")
                    proof = (data.get("proof_description") or "").strip()
                    if not isinstance(item_id, int) or not proof:
                        self._send_json(400, {"error": "item_id and proof_description are required."})
                        return

                    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
                    if not item:
                        self._send_json(404, {"error": "Found item not found."})
                        return
                    if item["report_type"] != "found":
                        self._send_json(400, {"error": "Claims can only be submitted against found items."})
                        return
                    if item["status"] == "returned":
                        self._send_json(400, {"error": "This item has already been verified and returned."})
                        return

                    dup = conn.execute(
                        "SELECT id FROM claims WHERE item_id = ? AND claimant_id = ? AND status IN ('pending', 'approved')",
                        (item_id, user["id"]),
                    ).fetchone()
                    if dup:
                        self._send_json(409, {"error": "You already have an active or approved claim for this item."})
                        return

                    if match_id is not None:
                        m_row = conn.execute("SELECT id FROM matches WHERE id = ? AND found_item_id = ?", (match_id, item_id)).fetchone()
                        if not m_row:
                            match_id = None

                    cur = conn.execute(
                        """
                        INSERT INTO claims (item_id, match_id, claimant_id, proof_description, status)
                        VALUES (?, ?, ?, ?, 'pending')
                        """,
                        (item_id, match_id, user["id"], proof),
                    )
                    claim_id = cur.lastrowid
                    conn.execute("UPDATE items SET status = 'claimed' WHERE id = ? AND status IN ('open', 'matched')", (item_id,))
                    if match_id:
                        conn.execute("UPDATE matches SET status = 'confirmed' WHERE id = ?", (match_id,))
                        m_info = conn.execute("SELECT lost_item_id FROM matches WHERE id = ?", (match_id,)).fetchone()
                        if m_info:
                            conn.execute(
                                "UPDATE items SET status = 'claimed' WHERE id = ? AND status IN ('open', 'matched')",
                                (m_info["lost_item_id"],),
                            )
                    conn.commit()
                    claim_row = dict(conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone())
                    self._send_json(201, {"claim": claim_row})
                    return

                # Stage 4: Admin Verification (Approve / Reject Claim)
                m_verify = re.fullmatch(r"/api/claims/(\d+)/verify", path)
                if m_verify:
                    if user["role"] != "admin":
                        self._send_json(403, {"error": "Only verification officers (admin) can verify claims."})
                        return
                    claim_id = int(m_verify.group(1))
                    decision = (data.get("decision") or "").strip().lower()
                    note = (data.get("verification_note") or "").strip()
                    if decision not in ("approved", "rejected"):
                        self._send_json(400, {"error": "decision must be 'approved' or 'rejected'."})
                        return

                    claim = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
                    if not claim:
                        self._send_json(404, {"error": "Claim not found."})
                        return
                    if claim["status"] != "pending":
                        self._send_json(400, {"error": f"Claim is already {claim['status']}."})
                        return

                    conn.execute(
                        """
                        UPDATE claims
                        SET status = ?, verified_by = ?, verification_note = ?, verified_at = datetime('now')
                        WHERE id = ?
                        """,
                        (decision, user["id"], note, claim_id),
                    )

                    if decision == "approved":
                        conn.execute("UPDATE items SET status = 'returned' WHERE id = ?", (claim["item_id"],))
                        if claim["match_id"]:
                            conn.execute("UPDATE matches SET status = 'confirmed' WHERE id = ?", (claim["match_id"],))
                            m_row = conn.execute("SELECT lost_item_id FROM matches WHERE id = ?", (claim["match_id"],)).fetchone()
                            if m_row:
                                conn.execute("UPDATE items SET status = 'returned' WHERE id = ?", (m_row["lost_item_id"],))
                        # Close any competing pending claims on the same item
                        conn.execute(
                            """
                            UPDATE claims
                            SET status = 'rejected', verified_by = ?,
                                verification_note = 'Item verified and returned to another claimant.',
                                verified_at = datetime('now')
                            WHERE item_id = ? AND id != ? AND status = 'pending'
                            """,
                            (user["id"], claim["item_id"], claim_id),
                        )
                    else:
                        # Check if any other pending claims remain for this item
                        other_pending = conn.execute(
                            "SELECT COUNT(*) FROM claims WHERE item_id = ? AND status = 'pending'",
                            (claim["item_id"],),
                        ).fetchone()[0]
                        if other_pending == 0:
                            has_match = conn.execute(
                                "SELECT COUNT(*) FROM matches WHERE found_item_id = ? AND status != 'dismissed'",
                                (claim["item_id"],),
                            ).fetchone()[0]
                            next_status = "matched" if has_match else "open"
                            conn.execute("UPDATE items SET status = ? WHERE id = ?", (next_status, claim["item_id"]))

                    conn.commit()
                    updated = dict(conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone())
                    self._send_json(200, {"claim": updated})
                    return

                self._send_json(404, {"error": "Endpoint not found"})

    return RequestHandler


def run_server(host: str = "127.0.0.1", port: int = 8000, db_path: str = DEFAULT_DB_PATH) -> ThreadingHTTPServer:
    """Instantiate and start the HTTP server."""
    app = PortalApp(db_path=db_path)
    server = ThreadingHTTPServer((host, port), make_handler(app))
    return server


if __name__ == "__main__":
    host = os.environ.get("LF_HOST", "127.0.0.1")
    port = int(os.environ.get("LF_PORT", "8000"))
    server = run_server(host=host, port=port)
    print(f"Lost & Found Portal running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server.")
        server.server_close()
