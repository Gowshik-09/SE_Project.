# Software Engineering Documentation: Campus Lost & Found Portal

## 1. Problem Statement & Scope
Students and staff frequently misplace or find belongings across campus buildings (libraries, lecture halls, cafeterias, sports complexes). Manual notice boards and chat groups are fragmented, lack structured search, and offer no formal ownership verification before handover.

The **Campus Lost & Found Portal** solves this with a clean 4-stage workflow (**Report → Match → Claim → Verify**) backed by **4 relational database tables** (`users`, `items`, `matches`, `claims`).

---

## 2. Software Requirements Specification (SRS)

### 2.1 User Roles
1. **User (Student / Staff)** — Can register/login, report lost or found items, view automatic matches, confirm/dismiss matches, and submit ownership claims with proof.
2. **Admin (Campus Verification Officer)** — Has all User permissions plus access to hidden verification clues (`secret_detail`) and the authority to **Approve** or **Reject** pending claims.

### 2.2 Functional Requirements
| ID | Requirement | Workflow Stage |
|---|---|---|
| FR-1 | Users can register and sign in securely using salted PBKDF2 password hashes. | Auth |
| FR-2 | Authenticated users can submit Lost or Found item reports with category, location, date, description, and optional hidden verification clue. | 1. Report |
| FR-3 | Users can search and filter reported items by type (`lost`/`found`), category, status, and keyword. | 1. Report |
| FR-4 | Upon reporting an item, the system automatically scores opposite-type items using category, keyword overlap, location, and date proximity, storing matches scoring $\ge 35\%$. | 2. Match |
| FR-5 | Users can confirm or dismiss suggested matches, or manually link a lost/found pair. | 2. Match |
| FR-6 | Users can submit an ownership claim on any non-returned Found item by providing proof of ownership. | 3. Claim |
| FR-7 | Hidden clues on Found items are withheld from general users and exposed only to the finder and Verification Officer. | 3. Claim / 4. Verify |
| FR-8 | Verification Officers review pending claims side-by-side against hidden clues and either Approve (marking item `returned`) or Reject (restoring item status). | 4. Verify |

### 2.3 Non-Functional Requirements
- **Zero-Dependency Portability**: Runs on standard Python 3 + SQLite without external package installation.
- **Data Integrity**: Enforced via SQLite `FOREIGN KEY` constraints, `CHECK` constraints, and unique `(lost_item_id, found_item_id)` pair constraints.
- **Security**: Password hashing via `hashlib.pbkdf2_hmac` (SHA-256, 100,000 iterations), `HttpOnly` session cookies, and role-based access control on verification endpoints.

---

## 3. Data Flow Diagrams (DFD)

### 3.1 DFD Level 0 — Context Diagram
```mermaid
flowchart LR
    U["User (Loser / Finder)"] -->|"Lost/Found Report, Claim Proof"| P(("0.0 Lost & Found Portal"))
    P -->|"Search Results, Matches, Claim Status"| U
    A["Admin / Verification Officer"] -->|"Approve / Reject Decision & Notes"| P
    P -->|"Pending Claims & Hidden Clues"| A
```

### 3.2 DFD Level 1 — Core 4-Stage Pipeline
```mermaid
flowchart TD
    U["User"] -->|"1. Item Details"| P1(("1.0 Report Item"))
    P1 -->|"Read/Validate User"| D1[("D1: users")]
    P1 -->|"Store Item"| D2[("D2: items")]
    P1 -->|"Trigger Matching"| P2(("2.0 Smart Match"))

    D2 -->|"Opposite-Type Items"| P2
    P2 -->|"Store Match Score & Status"| D3[("D3: matches")]
    P2 -->|"Suggested Matches"| U

    U -->|"3. Proof of Ownership"| P3(("3.0 Submit Claim"))
    D2 -->|"Verify Found Item Open"| P3
    P3 -->|"Create Pending Claim"| D4[("D4: claims")]
    P3 -->|"Update Item Status = claimed"| D2

    A["Admin / Officer"] -->|"4. Decision & Note"| P4(("4.0 Verify Claim"))
    D4 -->|"Pending Claims"| P4
    D2 -->|"Hidden secret_detail"| P4
    P4 -->|"Update Claim Status"| D4
    P4 -->|"Update Item = returned/open"| D2
    P4 -->|"Confirm Match"| D3
```

### 3.3 DFD Level 2 — Process 4.0 (Claim Verification)
```mermaid
flowchart LR
    D4[("D4: claims")] -->|"Fetch Pending Claim"| P41(("4.1 Compare Proof & Clue"))
    D2[("D2: items")] -->|"Fetch secret_detail"| P41
    P41 -->|"Side-by-Side View"| A["Verification Officer"]
    A -->|"Approve / Reject"| P42(("4.2 Record Decision"))
    P42 -->|"Set approved / rejected"| D4
    P42 -->|"If Approved: status = returned"| D2
    P42 -->|"If Rejected & no other claims: restore open/matched"| D2
```

---

## 4. Database Design (4 Normalized Tables)

### 4.1 Entity-Relationship Diagram
```mermaid
erDiagram
    USERS ||--o{ ITEMS : "reports"
    USERS ||--o{ CLAIMS : "submits"
    USERS ||--o{ CLAIMS : "verifies"
    ITEMS ||--o{ MATCHES : "lost_item_id"
    ITEMS ||--o{ MATCHES : "found_item_id"
    ITEMS ||--o{ CLAIMS : "claimed_item"
    MATCHES ||--o{ CLAIMS : "optional_link"

    USERS {
        int id PK
        text name
        text email UK
        text password_hash
        text role "user | admin"
        text created_at
    }
    ITEMS {
        int id PK
        int user_id FK
        text report_type "lost | found"
        text title
        text category
        text description
        text location
        text item_date
        text secret_detail
        text status "open | matched | claimed | returned"
        text created_at
    }
    MATCHES {
        int id PK
        int lost_item_id FK
        int found_item_id FK
        real score
        text reason
        text status "suggested | confirmed | dismissed"
        text created_at
    }
    CLAIMS {
        int id PK
        int item_id FK
        int match_id FK
        int claimant_id FK
        text proof_description
        text status "pending | approved | rejected"
        int verified_by FK
        text verification_note
        text created_at
        text verified_at
    }
```

---

## 5. Item Lifecycle State Diagram
```mermaid
stateDiagram-v2
    [*] --> open : Report Submitted
    open --> matched : Auto/Manual Match Found
    open --> claimed : Direct Claim Submitted
    matched --> claimed : Claim Submitted
    claimed --> returned : Officer Approves Claim
    claimed --> matched : Officer Rejects (has match)
    claimed --> open : Officer Rejects (no match)
    returned --> [*]
```

---

## 6. Test Cases Summary
| TC ID | Scenario | Expected Result |
|---|---|---|
| TC-01 | Initialize SQLite database | Exactly 4 tables (`users`, `items`, `matches`, `claims`) created |
| TC-02 | Report matching Lost and Found items | Auto-match row inserted in `matches` with score $\ge 35$ and both items promoted to `matched` |
| TC-03 | Non-owner views Found item via API | `secret_detail` is redacted (`""`) while `has_secret_detail` is `true` |
| TC-04 | Submit ownership claim on Found item | Claim stored as `pending`; item transitions to `claimed` |
| TC-05 | Regular user attempts `/api/claims/<id>/verify` | Returns HTTP `403 Forbidden` |
| TC-06 | Admin approves claim | Claim set to `approved`, item(s) set to `returned`, competing pending claims closed |
| TC-07 | Admin rejects claim | Claim set to `rejected`; item reverts to `matched` or `open` |
