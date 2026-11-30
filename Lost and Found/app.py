"""WSGI application and HTTP server for the Lost & Found Portal.

Production (Render + Gunicorn):
    gunicorn app:application --bind 0.0.0.0:$PORT --workers 1 --threads 4

Local development:
    python app.py
"""

from __future__ import annotations

import hmac
import hashlib
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from http import cookies
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from db import DEFAULT_DB_PATH, get_connection, hash_password, init_db, reset_demo_data, verify_password
from matching import refresh_matches_for_item

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

SESSION_COOKIE = "lf_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days

STATUS_REASONS = {
    200: "200 OK",
    201: "201 Created",
    400: "400 Bad Request",
    401: "401 Unauthorized",
    403: "403 Forbidden",
    404: "404 Not Found",
    405: "405 Method Not Allowed",
    409: "409 Conflict",
}


def _load_secret_key() -> bytes:
    """Resolve signing key from SECRET_KEY env var or a local key file."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key.encode("utf-8")
    key_path = os.path.join(BASE_DIR, ".secret_key")
    if os.path.isfile(key_path):
        with open(key_path, "r", encoding="utf-8") as f:
            val = f.read().strip()
            if val:
                return val.encode("utf-8")
    generated = secrets.token_hex(32)
    try:
        with open(key_path, "w", encoding="utf-8") as f:
            f.write(generated)
    except OSError:
        pass
    return generated.encode("utf-8")


SECRET_KEY = _load_secret_key()


def _sign_session(user_id: int) -> str:
    """Create an HMAC-signed stateless session token valid across workers."""
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = f"{user_id}.{exp}"
    sig = hmac.new(SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session(token: str) -> int | None:
    """Verify HMAC-signed session token and return user_id if valid and unexpired."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    uid_str, exp_str, sig = parts
    payload = f"{uid_str}.{exp_str}"
    expected = hmac.new(SECRET_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        uid = int(uid_str)
        exp = int(exp_str)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    return uid


def _json_response(
    start_response,
    status: int,
    payload: dict | list,
    extra_headers: list[tuple[str, str]] | None = None,
    head_only: bool = False,
) -> list[bytes]:
    body = json.dumps(payload).encode("utf-8")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    start_response(STATUS_REASONS.get(status, f"{status} OK"), headers)
    return [] if head_only else [body]


def _file_response(start_response, filepath: str, head_only: bool = False) -> list[bytes]:
    if not os.path.isfile(filepath):
        return _json_response(start_response, 404, {"error": "Not found"}, head_only=head_only)
    ctype, _ = mimetypes.guess_type(filepath)
    if not ctype:
        ctype = "application/octet-stream"
    with open(filepath, "rb") as f:
        data = f.read()
    full_type = f"{ctype}; charset=utf-8" if ctype.startswith("text/") or ctype == "application/javascript" else ctype
    headers = [
        ("Content-Type", full_type),
        ("Content-Length", str(len(data))),
    ]
    start_response("200 OK", headers)
    return [] if head_only else [data]


def _read_json(environ: dict) -> dict:
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError:
        length = 0
    if length <= 0:
        return {}
    raw = environ["wsgi.input"].read(length)
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _get_session_token(environ: dict) -> str | None:
    raw_cookie = environ.get("HTTP_COOKIE", "")
    if not raw_cookie:
        return None
    c = cookies.SimpleCookie()
    try:
        c.load(raw_cookie)
    except cookies.CookieError:
        return None
    morsel = c.get(SESSION_COOKIE)
    return morsel.value if morsel else None


def _current_user(conn: sqlite3.Connection, environ: dict) -> dict | None:
    token = _get_session_token(environ)
    if not token:
        return None
    user_id = _verify_session(token)
    if not user_id:
        return None
    row = conn.execute(
        "SELECT id, name, email, role, created_at FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def _set_session_header(user_id: int) -> tuple[str, str]:
    token = _sign_session(user_id)
    return ("Set-Cookie", f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}")


def _clear_session_header() -> tuple[str, str]:
    return ("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; Max-Age=0; SameSite=Lax")


def create_wsgi_app(db_path: str = DEFAULT_DB_PATH):
    """Initialize SQLite database and return a Gunicorn-compatible WSGI callable."""
    init_db(db_path, seed=True)

    def wsgi_app(environ: dict, start_response):
        method = (environ.get("REQUEST_METHOD") or "GET").upper()
        path = environ.get("PATH_INFO") or "/"
        query = parse_qs(environ.get("QUERY_STRING") or "")
        head_only = method == "HEAD"

        # Support GET and HEAD (needed for UptimeRobot & Render health checks)
        if method in ("GET", "HEAD"):
            if path in ("/health", "/healthz", "/api/health"):
                return _json_response(
                    start_response,
                    200,
                    {"status": "ok", "tables": ["users", "items", "matches", "claims"]},
                    head_only=head_only,
                )

            if path.startswith("/api/"):
                return _handle_api_get(db_path, environ, start_response, path, query, head_only)

            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            safe_path = os.path.normpath(os.path.join(STATIC_DIR, rel))
            if not safe_path.startswith(os.path.normpath(STATIC_DIR)):
                return _json_response(start_response, 403, {"error": "Forbidden"}, head_only=head_only)
            if not os.path.exists(safe_path):
                safe_path = os.path.join(STATIC_DIR, "index.html")
            return _file_response(start_response, safe_path, head_only=head_only)

        if method == "POST":
            if not path.startswith("/api/"):
                return _json_response(start_response, 404, {"error": "Not found"})
            return _handle_api_post(db_path, environ, start_response, path)

        if method == "DELETE":
            m = re.fullmatch(r"/api/items/(\d+)", path)
            if not m:
                return _json_response(start_response, 404, {"error": "Not found"})
            item_id = int(m.group(1))
            with get_connection(db_path) as conn:
                user = _current_user(conn, environ)
                if not user:
                    return _json_response(start_response, 401, {"error": "Authentication required. Please sign in first."})
                item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
                if not item:
                    return _json_response(start_response, 404, {"error": "Item not found"})
                if user["role"] != "admin" and item["user_id"] != user["id"]:
                    return _json_response(start_response, 403, {"error": "You can only delete your own reports."})
                if item["status"] == "returned" and user["role"] != "admin":
                    return _json_response(start_response, 400, {"error": "Returned items cannot be deleted by users."})
                conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            return _json_response(start_response, 200, {"deleted": item_id})

        return _json_response(start_response, 405, {"error": "Method not allowed"})

    return wsgi_app


def _handle_api_get(
    db_path: str,
    environ: dict,
    start_response,
    path: str,
    query: dict[str, list[str]],
    head_only: bool,
) -> list[bytes]:
    with get_connection(db_path) as conn:
        user = _current_user(conn, environ)

        if path == "/api/auth/me":
            return _json_response(start_response, 200, {"user": user}, head_only=head_only)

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
            return _json_response(start_response, 200, stats, head_only=head_only)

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
                can_see_secret = bool(user and (user["role"] == "admin" or user["id"] == d["user_id"]))
                if d["report_type"] == "found" and not can_see_secret:
                    d["secret_detail"] = ""
                d["has_secret_detail"] = bool(row["secret_detail"])
                items_out.append(d)
            return _json_response(start_response, 200, {"items": items_out}, head_only=head_only)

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
            return _json_response(start_response, 200, {"matches": [dict(r) for r in rows]}, head_only=head_only)

        if path == "/api/claims":
            if not user:
                return _json_response(start_response, 200, {"claims": []}, head_only=head_only)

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
                if user["role"] != "admin" and user["id"] != d["finder_id"]:
                    d["item_secret_detail"] = ""
                claims_out.append(d)
            return _json_response(start_response, 200, {"claims": claims_out}, head_only=head_only)

        return _json_response(start_response, 404, {"error": "Endpoint not found"}, head_only=head_only)


def _handle_api_post(db_path: str, environ: dict, start_response, path: str) -> list[bytes]:
    data = _read_json(environ)

    if path == "/api/auth/logout":
        return _json_response(start_response, 200, {"ok": True}, [_clear_session_header()])

    if path == "/api/reset-demo":
        reset_demo_data(db_path)
        return _json_response(start_response, 200, {"ok": True, "message": "Demo data reset cleanly."})

    with get_connection(db_path) as conn:
        if path == "/api/auth/register":
            name = (data.get("name") or "").strip()
            email = (data.get("email") or "").strip().lower()
            password = data.get("password") or ""
            if not name or not email or len(password) < 4:
                return _json_response(start_response, 400, {"error": "Name, valid email, and password (min 4 chars) are required."})
            existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if existing:
                return _json_response(start_response, 409, {"error": "An account with that email already exists."})
            cur = conn.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'user')",
                (name, email, hash_password(password)),
            )
            user_id = cur.lastrowid
            user = dict(conn.execute("SELECT id, name, email, role, created_at FROM users WHERE id = ?", (user_id,)).fetchone())
            return _json_response(start_response, 201, {"user": user}, [_set_session_header(user_id)])

        if path == "/api/auth/login":
            email = (data.get("email") or "").strip().lower()
            password = data.get("password") or ""
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                return _json_response(start_response, 401, {"error": "Invalid email or password."})
            user = {k: row[k] for k in ("id", "name", "email", "role", "created_at")}
            return _json_response(start_response, 200, {"user": user}, [_set_session_header(row["id"])])

        user = _current_user(conn, environ)
        if not user:
            return _json_response(start_response, 401, {"error": "Authentication required. Please sign in first."})

        if path == "/api/items":
            report_type = (data.get("report_type") or "").strip().lower()
            title = (data.get("title") or "").strip()
            category = (data.get("category") or "").strip()
            description = (data.get("description") or "").strip()
            location = (data.get("location") or "").strip()
            item_date = (data.get("item_date") or "").strip()
            secret_detail = (data.get("secret_detail") or "").strip()

            if report_type not in ("lost", "found"):
                return _json_response(start_response, 400, {"error": "report_type must be 'lost' or 'found'."})
            if not all([title, category, description, location, item_date]):
                return _json_response(start_response, 400, {"error": "Title, category, description, location, and date are required."})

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
            item = dict(conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone())
            return _json_response(start_response, 201, {"item": item, "matches_created": new_matches})

        if path == "/api/matches/manual":
            lost_id = data.get("lost_item_id")
            found_id = data.get("found_item_id")
            if not isinstance(lost_id, int) or not isinstance(found_id, int):
                return _json_response(start_response, 400, {"error": "lost_item_id and found_item_id integers are required."})
            lost_item = conn.execute("SELECT * FROM items WHERE id = ? AND report_type = 'lost'", (lost_id,)).fetchone()
            found_item = conn.execute("SELECT * FROM items WHERE id = ? AND report_type = 'found'", (found_id,)).fetchone()
            if not lost_item or not found_item:
                return _json_response(start_response, 404, {"error": "Valid lost and found items are required."})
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
            match_row = dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
            return _json_response(start_response, 201, {"match": match_row})

        m_match = re.fullmatch(r"/api/matches/(\d+)/status", path)
        if m_match:
            match_id = int(m_match.group(1))
            new_status = (data.get("status") or "").strip().lower()
            if new_status not in ("confirmed", "dismissed"):
                return _json_response(start_response, 400, {"error": "Status must be 'confirmed' or 'dismissed'."})
            match_row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
            if not match_row:
                return _json_response(start_response, 404, {"error": "Match not found."})
            conn.execute("UPDATE matches SET status = ? WHERE id = ?", (new_status, match_id))
            if new_status == "confirmed":
                conn.execute(
                    "UPDATE items SET status = 'matched' WHERE id IN (?, ?) AND status = 'open'",
                    (match_row["lost_item_id"], match_row["found_item_id"]),
                )
            updated = dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
            return _json_response(start_response, 200, {"match": updated})

        if path == "/api/claims":
            item_id = data.get("item_id")
            match_id = data.get("match_id")
            proof = (data.get("proof_description") or "").strip()
            if not isinstance(item_id, int) or not proof:
                return _json_response(start_response, 400, {"error": "item_id and proof_description are required."})

            item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not item:
                return _json_response(start_response, 404, {"error": "Found item not found."})
            if item["report_type"] != "found":
                return _json_response(start_response, 400, {"error": "Claims can only be submitted against found items."})
            if item["status"] == "returned":
                return _json_response(start_response, 400, {"error": "This item has already been verified and returned."})

            dup = conn.execute(
                "SELECT id FROM claims WHERE item_id = ? AND claimant_id = ? AND status IN ('pending', 'approved')",
                (item_id, user["id"]),
            ).fetchone()
            if dup:
                return _json_response(start_response, 409, {"error": "You already have an active or approved claim for this item."})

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
            claim_row = dict(conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone())
            return _json_response(start_response, 201, {"claim": claim_row})

        m_verify = re.fullmatch(r"/api/claims/(\d+)/verify", path)
        if m_verify:
            if user["role"] != "admin":
                return _json_response(start_response, 403, {"error": "Only verification officers (admin) can verify claims."})
            claim_id = int(m_verify.group(1))
            decision = (data.get("decision") or "").strip().lower()
            note = (data.get("verification_note") or "").strip()
            if decision not in ("approved", "rejected"):
                return _json_response(start_response, 400, {"error": "decision must be 'approved' or 'rejected'."})

            claim = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
            if not claim:
                return _json_response(start_response, 404, {"error": "Claim not found."})
            if claim["status"] != "pending":
                return _json_response(start_response, 400, {"error": f"Claim is already {claim['status']}."})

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

            updated = dict(conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone())
            return _json_response(start_response, 200, {"claim": updated})

        return _json_response(start_response, 404, {"error": "Endpoint not found"})


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args) -> None:
        if os.environ.get("LF_QUIET") != "1":
            super().log_message(format, *args)


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


# WSGI entrypoint for Gunicorn (`gunicorn app:application`)
application = create_wsgi_app()


def run_server(host: str = "127.0.0.1", port: int = 8000, db_path: str = DEFAULT_DB_PATH) -> ThreadingWSGIServer:
    """Create and bind a threaded local WSGI server."""
    wsgi_app = create_wsgi_app(db_path=db_path)
    server = ThreadingWSGIServer((host, port), _QuietHandler)
    server.set_app(wsgi_app)
    return server


if __name__ == "__main__":
    host = os.environ.get("LF_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", os.environ.get("LF_PORT", "8000")))
    server = run_server(host=host, port=port)
    print(f"Lost & Found Portal running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server.")
        server.server_close()
