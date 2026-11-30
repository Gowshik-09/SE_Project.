"""Automated unit and integration tests for the Lost & Found Portal."""

from __future__ import annotations

import http.cookiejar
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date

os.environ["LF_QUIET"] = "1"

import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import run_server
from db import get_connection, init_db
from matching import compute_match_score


class TestMatchingUnit(unittest.TestCase):
    def test_high_similarity_pair_scores_above_threshold(self) -> None:
        today = date.today().isoformat()
        lost = {
            "title": "Black Sony Headphones WH-1000XM4",
            "category": "Electronics",
            "description": "Left my black Sony noise cancelling headphones in case.",
            "location": "Engineering Block",
            "item_date": today,
        }
        found = {
            "title": "Sony WH-1000XM4 Black Headphones",
            "category": "Electronics",
            "description": "Found black Sony headphones inside carrying case.",
            "location": "Engineering Block",
            "item_date": today,
        }
        score, reason = compute_match_score(lost, found)
        self.assertGreaterEqual(score, 75.0)
        self.assertIn("Same category", reason)
        self.assertIn("Exact location", reason)

    def test_unrelated_items_score_low(self) -> None:
        lost = {
            "title": "Red Wool Scarf",
            "category": "Accessories",
            "description": "Knitted red scarf",
            "location": "Cafeteria",
            "item_date": "2026-11-01",
        }
        found = {
            "title": "USB Flash Drive 64GB",
            "category": "Electronics",
            "description": "Silver SanDisk pendrive",
            "location": "Computer Lab",
            "item_date": "2026-11-25",
        }
        score, _ = compute_match_score(lost, found)
        self.assertLess(score, 35.0)


class TestPortalEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        init_db(self.db_path, seed=True)
        self.server = run_server(host="127.0.0.1", port=0, db_path=self.db_path)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp_dir.cleanup()

    def _new_client(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

        def request(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            url = f"http://127.0.0.1:{self.port}{path}"
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Content-Type", "application/json")
            try:
                with opener.open(req) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                payload = json.loads(err.read().decode("utf-8"))
                err.close()
                return err.code, payload

        return request

    def test_exactly_four_tables_exist(self) -> None:
        with get_connection(self.db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        self.assertEqual(tables, {"users", "items", "matches", "claims"})

    def test_full_report_match_claim_verify_workflow(self) -> None:
        student = self._new_client()
        finder = self._new_client()
        officer = self._new_client()

        # Login seeded users
        status, _ = student("POST", "/api/auth/login", {"email": "ananya@campus.edu", "password": "student123"})
        self.assertEqual(status, 200)
        status, _ = finder("POST", "/api/auth/login", {"email": "rohan@campus.edu", "password": "student123"})
        self.assertEqual(status, 200)
        status, _ = officer("POST", "/api/auth/login", {"email": "admin@campus.edu", "password": "admin123"})
        self.assertEqual(status, 200)

        today = date.today().isoformat()

        # Stage 1: Student reports lost item
        status, lost_res = student(
            "POST",
            "/api/items",
            {
                "report_type": "lost",
                "title": "Green AirPods Pro Case",
                "category": "Electronics",
                "description": "Lost green silicone AirPods Pro case near Lecture Hall B.",
                "location": "Lecture Hall B",
                "item_date": today,
                "secret_detail": "Engraved initials AS inside lid",
            },
        )
        self.assertEqual(status, 201)
        lost_id = lost_res["item"]["id"]

        # Stage 1 + 2: Finder reports matching found item -> auto-match triggered
        status, found_res = finder(
            "POST",
            "/api/items",
            {
                "report_type": "found",
                "title": "AirPods Pro in Green Case",
                "category": "Electronics",
                "description": "Found AirPods Pro with green silicone cover outside Lecture Hall B.",
                "location": "Lecture Hall B",
                "item_date": today,
                "secret_detail": "Lid engraving says AS",
            },
        )
        self.assertEqual(status, 201)
        found_id = found_res["item"]["id"]
        self.assertGreaterEqual(len(found_res["matches_created"]), 1)
        match_id = found_res["matches_created"][0]["id"]
        self.assertEqual(found_res["matches_created"][0]["lost_item_id"], lost_id)

        # Privacy check: Student browsing items must NOT see finder's hidden secret_detail
        status, items_list = student("GET", "/api/items?type=found")
        self.assertEqual(status, 200)
        found_item_view = next(i for i in items_list["items"] if i["id"] == found_id)
        self.assertEqual(found_item_view["secret_detail"], "")
        self.assertTrue(found_item_view["has_secret_detail"])

        # Stage 2: Confirm match
        status, m_res = student("POST", f"/api/matches/{match_id}/status", {"status": "confirmed"})
        self.assertEqual(status, 200)
        self.assertEqual(m_res["match"]["status"], "confirmed")

        # Stage 3: Student submits claim
        status, claim_res = student(
            "POST",
            "/api/claims",
            {
                "item_id": found_id,
                "match_id": match_id,
                "proof_description": "It has AS engraved inside the charging case lid.",
            },
        )
        self.assertEqual(status, 201)
        claim_id = claim_res["claim"]["id"]
        self.assertEqual(claim_res["claim"]["status"], "pending")

        # Duplicate pending claim by same user should fail
        status, _ = student(
            "POST",
            "/api/claims",
            {"item_id": found_id, "proof_description": "Duplicate attempt"},
        )
        self.assertEqual(status, 409)

        # Non-admin cannot verify claims
        status, _ = student(
            "POST",
            f"/api/claims/{claim_id}/verify",
            {"decision": "approved", "verification_note": "Self approve"},
        )
        self.assertEqual(status, 403)

        # Stage 4: Officer sees hidden secret_detail and approves claim
        status, officer_claims = officer("GET", "/api/claims")
        self.assertEqual(status, 200)
        target_claim = next(c for c in officer_claims["claims"] if c["id"] == claim_id)
        self.assertEqual(target_claim["item_secret_detail"], "Lid engraving says AS")

        status, v_res = officer(
            "POST",
            f"/api/claims/{claim_id}/verify",
            {"decision": "approved", "verification_note": "Engraving AS verified."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(v_res["claim"]["status"], "approved")

        # Both lost & found items should now be marked 'returned'
        status, final_items = officer("GET", "/api/items")
        by_id = {i["id"]: i for i in final_items["items"]}
        self.assertEqual(by_id[lost_id]["status"], "returned")
        self.assertEqual(by_id[found_id]["status"], "returned")

    def test_rejected_claim_restores_item_status(self) -> None:
        student = self._new_client()
        officer = self._new_client()
        student("POST", "/api/auth/login", {"email": "ananya@campus.edu", "password": "student123"})
        officer("POST", "/api/auth/login", {"email": "admin@campus.edu", "password": "admin123"})

        # Seeded item #7 is the open Brown Leather Wallet
        status, claim_res = student(
            "POST",
            "/api/claims",
            {"item_id": 7, "proof_description": "Wrong metro card number 0000"},
        )
        self.assertEqual(status, 201)
        claim_id = claim_res["claim"]["id"]

        status, v_res = officer(
            "POST",
            f"/api/claims/{claim_id}/verify",
            {"decision": "rejected", "verification_note": "Card digits did not match."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(v_res["claim"]["status"], "rejected")

        status, items_res = officer("GET", "/api/items")
        wallet = next(i for i in items_res["items"] if i["id"] == 7)
        self.assertEqual(wallet["status"], "open")

    def test_uptimerobot_head_and_health_endpoints(self) -> None:
        import http.client
        import wsgi

        self.assertTrue(callable(wsgi.app))

        for path in ("/", "/health", "/healthz", "/api/health"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port)
            conn.request("HEAD", path)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            self.assertEqual(resp.status, 200, f"HEAD {path} should return 200")
            self.assertEqual(body, b"", f"HEAD {path} should return empty body")

        client = self._new_client()
        status, data = client("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")


if __name__ == "__main__":
    unittest.main()
