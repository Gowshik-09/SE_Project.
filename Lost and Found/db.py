"""Database layer for the Lost & Found Portal.

Defines exactly 4 normalized tables:
  1. users   - Reporters, claimants, and verification officers/admins
  2. items   - Lost and found item reports
  3. matches - System-suggested or confirmed links between lost & found items
  4. claims  - Ownership claims submitted against found items and their verification status
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
import secrets
import sqlite3
from datetime import date, timedelta
from typing import Iterator

DEFAULT_DB_PATH = os.environ.get(
    "LF_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "lost_and_found.db"),
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'admin')) DEFAULT 'user',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    report_type TEXT NOT NULL CHECK (report_type IN ('lost', 'found')),
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    location TEXT NOT NULL,
    item_date TEXT NOT NULL,
    secret_detail TEXT DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('open', 'matched', 'claimed', 'returned')) DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lost_item_id INTEGER NOT NULL,
    found_item_id INTEGER NOT NULL,
    score REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('suggested', 'confirmed', 'dismissed')) DEFAULT 'suggested',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (lost_item_id, found_item_id),
    FOREIGN KEY (lost_item_id) REFERENCES items(id) ON DELETE CASCADE,
    FOREIGN KEY (found_item_id) REFERENCES items(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    match_id INTEGER,
    claimant_id INTEGER NOT NULL,
    proof_description TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')) DEFAULT 'pending',
    verified_by INTEGER,
    verification_note TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    verified_at TEXT,
    FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE,
    FOREIGN KEY (match_id) REFERENCES matches(id) ON DELETE SET NULL,
    FOREIGN KEY (claimant_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (verified_by) REFERENCES users(id) ON DELETE SET NULL
);
"""


def hash_password(password: str, salt: str | None = None) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256."""
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored salt$digest string."""
    if "$" not in stored_hash:
        return False
    salt, _ = stored_hash.split("$", 1)
    return secrets.compare_digest(hash_password(password, salt), stored_hash)


@contextmanager
def get_connection(db_path: str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection, yield it inside a transaction, and always close it."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str = DEFAULT_DB_PATH, seed: bool = True) -> None:
    """Create the 4 tables if needed and optionally seed demo data if empty."""
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        if seed:
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if count == 0:
                seed_demo_data(conn)


def reset_demo_data(db_path: str = DEFAULT_DB_PATH) -> None:
    """Clear all 4 tables and re-seed fresh demo data for presentations."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = OFF;
            DELETE FROM claims;
            DELETE FROM matches;
            DELETE FROM items;
            DELETE FROM users;
            DELETE FROM sqlite_sequence;
            PRAGMA foreign_keys = ON;
            """
        )
        seed_demo_data(conn)


def seed_demo_data(conn: sqlite3.Connection) -> None:
    """Insert realistic campus Lost & Found sample data across all 4 workflow stages."""
    from matching import refresh_matches_for_item

    today = date.today()
    d1 = (today - timedelta(days=3)).isoformat()
    d2 = (today - timedelta(days=2)).isoformat()
    d3 = (today - timedelta(days=1)).isoformat()
    d4 = today.isoformat()

    users = [
        ("Ananya Sharma", "ananya@campus.edu", hash_password("student123"), "user"),
        ("Rohan Verma", "rohan@campus.edu", hash_password("student123"), "user"),
        ("Priya Nair", "priya@campus.edu", hash_password("student123"), "user"),
        ("Campus Security Officer", "admin@campus.edu", hash_password("admin123"), "admin"),
    ]
    conn.executemany(
        "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
        users,
    )

    items = [
        # Pair 1: Auto-matched (Open Lost + Open Found) -> Ready to Match & Claim
        (
            1,
            "lost",
            "Blue Casio Scientific Calculator fx-991EX",
            "Electronics",
            "Lost my blue Casio fx-991EX scientific calculator with a small name sticker on the back cover after the Discrete Math exam.",
            "Main Auditorium",
            d2,
            "Sticker says A. Sharma inside battery cover",
            "matched",
        ),
        (
            2,
            "found",
            "Casio fx-991EX Calculator (Blue)",
            "Electronics",
            "Found a blue Casio scientific calculator left on row 4 desk in the Main Auditorium after morning exam.",
            "Main Auditorium",
            d2,
            "Initials A. Sharma written inside cover",
            "matched",
        ),
        # Pair 2: Found item with a Pending Claim -> Ready for Admin Verify
        (
            3,
            "lost",
            "Black Dell 65W USB-C Laptop Charger",
            "Electronics",
            "Left my black Dell USB-C laptop charger near the window charging sockets in the Central Library 2nd floor.",
            "Central Library",
            d3,
            "White tape wrapped near USB-C plug",
            "claimed",
        ),
        (
            2,
            "found",
            "Black Dell USB-C Laptop Adapter",
            "Electronics",
            "Picked up a black Dell 65W Type-C charger at Central Library 2nd floor reading table.",
            "Central Library",
            d3,
            "Has a strip of white medical tape near tip",
            "claimed",
        ),
        # Pair 3: Completed workflow (Returned)
        (
            1,
            "lost",
            "Silver HydroFlask Water Bottle",
            "Personal",
            "Misplaced silver insulated bottle with mountain sticker near Basketball Court.",
            "Sports Complex",
            d1,
            "Dented bottom edge + green mountain decal",
            "returned",
        ),
        (
            3,
            "found",
            "Silver Insulated Water Bottle",
            "Personal",
            "Found a silver steel water bottle on bench outside Basketball Court.",
            "Sports Complex",
            d1,
            "Mountain sticker and small dent on base",
            "returned",
        ),
        # Unmatched Open items
        (
            3,
            "found",
            "Brown Leather Wallet with Metro Card",
            "Wallet & ID",
            "Found a brown leather bifold wallet near Cafeteria Gate 2. Contains a metro card and two receipts.",
            "Campus Cafeteria",
            d4,
            "Metro card ending in 4821",
            "open",
        ),
        (
            1,
            "lost",
            "Navy Blue Umbrella (Foldable)",
            "Accessories",
            "Left a compact navy blue foldable umbrella on the shuttle bus stop bench.",
            "Main Gate Bus Stop",
            d4,
            "Wooden handle with tiny scratch",
            "open",
        ),
    ]

    conn.executemany(
        """
        INSERT INTO items (
            user_id, report_type, title, category, description,
            location, item_date, secret_detail, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        items,
    )

    # Generate automatic matches for open/matched/claimed pairs
    for item_id in range(1, 9):
        refresh_matches_for_item(conn, item_id)

    # Ensure Pair 3 (returned HydroFlask example) also has its match record for full lineage
    conn.execute(
        """
        INSERT OR IGNORE INTO matches (lost_item_id, found_item_id, score, reason, status)
        VALUES (5, 6, 92.5, 'Same category · Shared keywords (bottle, silver, water) · Exact location · Same date', 'confirmed')
        """
    )

    # Confirm match for Pair 2 and Pair 3
    conn.execute("UPDATE matches SET status = 'confirmed' WHERE lost_item_id = 3 AND found_item_id = 4")
    conn.execute("UPDATE matches SET status = 'confirmed' WHERE lost_item_id = 5 AND found_item_id = 6")

    match_pair_2 = conn.execute(
        "SELECT id FROM matches WHERE lost_item_id = 3 AND found_item_id = 4"
    ).fetchone()
    match_pair_3 = conn.execute(
        "SELECT id FROM matches WHERE lost_item_id = 5 AND found_item_id = 6"
    ).fetchone()

    # Pending claim (for Stage 4 Verify demonstration)
    conn.execute(
        """
        INSERT INTO claims (item_id, match_id, claimant_id, proof_description, status)
        VALUES (?, ?, ?, ?, 'pending')
        """,
        (
            4,
            match_pair_2["id"] if match_pair_2 else None,
            3,
            "It has a strip of white medical tape wrapped near the USB-C plug to stop cable fraying.",
        ),
    )

    # Approved/Verified claim (Completed workflow example)
    conn.execute(
        """
        INSERT INTO claims (
            item_id, match_id, claimant_id, proof_description,
            status, verified_by, verification_note, verified_at
        )
        VALUES (?, ?, ?, ?, 'approved', ?, ?, datetime('now'))
        """,
        (
            6,
            match_pair_3["id"] if match_pair_3 else None,
            1,
            "Has a green mountain decal on the side and a small dent along the bottom rim.",
            4,
            "Secret markings matched found report. Handed over at Security Desk.",
        ),
    )

    conn.commit()
