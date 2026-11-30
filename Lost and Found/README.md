# Campus Lost & Found Portal

A clean, zero-dependency web application built for a **Software Engineering** course project, implementing the 4-stage workflow (**Report → Match → Claim → Verify**) over **4 normalized SQLite tables** (`users`, `items`, `matches`, `claims`).

## Features
- **Stage 1 — Report**: Report Lost or Found items with category, location, date, description, and an optional hidden verification clue (`secret_detail`).
- **Stage 2 — Match**: Automatic scoring engine (`matching.py`) pairs Lost and Found reports by category, keyword overlap, location, and date proximity; supports confirming, dismissing, or manually linking pairs.
- **Stage 3 — Claim**: Claimants submit proof of ownership against Found items. Hidden clues on Found items remain protected from public view.
- **Stage 4 — Verify**: Verification Officers (`admin`) review claimant proof side-by-side against the finder's hidden clue and approve (marking items `returned`) or reject claims.

## Quick Start
Requires **Python 3.10+** (no external packages needed):

```powershell
cd "d:\Projects\Project - 2 (SE)\Lost and Found"
python app.py
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

### Demo Accounts (1-Click Login in UI)
| Role | Email | Password |
|---|---|---|
| Student | `ananya@campus.edu` | `student123` |
| Finder (Student) | `rohan@campus.edu` | `student123` |
| Verification Officer (Admin) | `admin@campus.edu` | `admin123` |

## Run Automated Tests
```powershell
cd "d:\Projects\Project - 2 (SE)\Lost and Found"
python -m unittest discover -s tests -v
```

## Project Structure
- `app.py` — HTTP server and REST API (`/api/items`, `/api/matches`, `/api/claims`, `/api/auth/*`, `/api/stats`)
- `db.py` — SQLite schema (4 tables), password hashing, and campus demo seed data
- `matching.py` — Lost ↔ Found similarity scoring and auto-matching logic
- `static/` — Frontend HTML, CSS, and JavaScript (`index.html`, `styles.css`, `app.js`)
- `docs/SE_DOCUMENTATION.md` — SRS, DFD Level 0/1/2, ER Diagram, State Diagram, and Test Cases
- `tests/test_portal.py` — End-to-end API and unit tests
