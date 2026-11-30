"""Smart matching engine for Lost & Found items.

Computes similarity scores (0 to 100) between lost and found reports based on:
  - Category exact match (35 pts)
  - Title & description token overlap (up to 40 pts)
  - Location similarity (up to 15 pts)
  - Date proximity within 7 days (up to 10 pts)
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date

STOPWORDS = {
    "the", "a", "an", "and", "or", "in", "on", "at", "near", "with", "of",
    "to", "for", "my", "is", "was", "left", "lost", "found", "item", "picked",
    "up", "after", "by", "from", "this", "that", "it", "has", "have",
}

MATCH_THRESHOLD = 48.0


def tokenize(text: str) -> set[str]:
    """Extract meaningful lowercase alphanumeric tokens from text."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) > 1 and w not in STOPWORDS}


def compute_match_score(lost_item: sqlite3.Row | dict, found_item: sqlite3.Row | dict) -> tuple[float, str]:
    """Return (score_0_to_100, human_readable_reason) for a lost/found pair."""
    score = 0.0
    reasons: list[str] = []

    # 1. Category match (35 pts)
    lost_cat = (lost_item["category"] or "").strip().lower()
    found_cat = (found_item["category"] or "").strip().lower()
    if lost_cat and lost_cat == found_cat:
        score += 35.0
        reasons.append("Same category")

    # 2. Keyword overlap across title + description (up to 40 pts)
    lost_tokens = tokenize(f"{lost_item['title']} {lost_item['description']}")
    found_tokens = tokenize(f"{found_item['title']} {found_item['description']}")
    overlap = lost_tokens & found_tokens
    union = lost_tokens | found_tokens
    if union and overlap:
        jaccard = len(overlap) / len(union)
        # Boost slightly when multiple shared keywords exist so concise descriptions score fairly
        keyword_pts = min(40.0, jaccard * 75.0 + min(len(overlap), 4) * 3.0)
        score += keyword_pts
        sample = ", ".join(sorted(overlap)[:4])
        reasons.append(f"Shared keywords ({sample})")

    # 3. Location similarity (up to 15 pts)
    lost_loc = (lost_item["location"] or "").strip().lower()
    found_loc = (found_item["location"] or "").strip().lower()
    if lost_loc and found_loc:
        if lost_loc == found_loc:
            score += 15.0
            reasons.append("Exact location")
        elif tokenize(lost_loc) & tokenize(found_loc):
            score += 9.0
            reasons.append("Nearby location")

    # 4. Date proximity (up to 10 pts)
    try:
        d_lost = date.fromisoformat(lost_item["item_date"])
        d_found = date.fromisoformat(found_item["item_date"])
        diff_days = abs((d_found - d_lost).days)
        if diff_days == 0:
            score += 10.0
            reasons.append("Same date")
        elif diff_days <= 3:
            score += 7.0
            reasons.append(f"{diff_days}d apart")
        elif diff_days <= 7:
            score += 4.0
            reasons.append(f"{diff_days}d apart")
    except (ValueError, TypeError):
        pass

    return round(min(score, 100.0), 1), " · ".join(reasons)


def refresh_matches_for_item(conn: sqlite3.Connection, item_id: int) -> list[dict]:
    """Compare a newly reported or updated item against opposite-type items and upsert matches."""
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not item or item["status"] == "returned":
        return []

    opposite_type = "found" if item["report_type"] == "lost" else "lost"
    candidates = conn.execute(
        "SELECT * FROM items WHERE report_type = ? AND status != 'returned'",
        (opposite_type,),
    ).fetchall()

    created_or_updated: list[dict] = []
    for cand in candidates:
        lost_item = item if item["report_type"] == "lost" else cand
        found_item = cand if item["report_type"] == "lost" else item
        score, reason = compute_match_score(lost_item, found_item)
        if score < MATCH_THRESHOLD:
            continue

        existing = conn.execute(
            "SELECT id, status FROM matches WHERE lost_item_id = ? AND found_item_id = ?",
            (lost_item["id"], found_item["id"]),
        ).fetchone()

        if existing:
            conn.execute(
                "UPDATE matches SET score = ?, reason = ? WHERE id = ?",
                (score, reason, existing["id"]),
            )
            match_id = existing["id"]
            status = existing["status"]
        else:
            cur = conn.execute(
                """
                INSERT INTO matches (lost_item_id, found_item_id, score, reason, status)
                VALUES (?, ?, ?, ?, 'suggested')
                """,
                (lost_item["id"], found_item["id"], score, reason),
            )
            match_id = cur.lastrowid
            status = "suggested"

        # Promote open items to 'matched' when a strong match is found
        if item["status"] == "open":
            conn.execute("UPDATE items SET status = 'matched' WHERE id = ?", (item["id"],))
        if cand["status"] == "open":
            conn.execute("UPDATE items SET status = 'matched' WHERE id = ?", (cand["id"],))

        created_or_updated.append(
            {
                "id": match_id,
                "lost_item_id": lost_item["id"],
                "found_item_id": found_item["id"],
                "score": score,
                "reason": reason,
                "status": status,
            }
        )

    created_or_updated.sort(key=lambda m: m["score"], reverse=True)
    return created_or_updated
