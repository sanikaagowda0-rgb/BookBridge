# BookBridge — CSE Digital Public Library & Community Book Exchange

An exclusive **Python + Flask + SQLite** digital library and peer book exchange platform built for **Computer Science and Engineering (CSE)** students.

---

## Core Capabilities

- **CSE-Only Textbook Catalogue**: 43 textbooks organized strictly across **13 CSE categories**:
  - Programming Languages
  - Data Structures and Algorithms
  - Database Management Systems
  - Operating Systems
  - Computer Networks
  - Software Engineering
  - Web Development
  - Artificial Intelligence
  - Machine Learning
  - Computer Organization and Architecture
  - Cybersecurity
  - Cloud Computing
  - Computer Science Mathematics
- **Separate Authentication Portals**:
  - **Student Login** (`/student/login`) & **Student Register** (`/student/register`)
  - **Librarian Login** (`/librarian/login`) accepting **email or username**
  - Strict role-based authorization preventing students from accessing librarian routes or marking physical books returned.
- **Full Sidebar Librarian Dashboard** (`/librarian`):
  1. Dashboard Overview (8 live SQLite KPI cards + availability, borrow workflow & category bar charts)
  2. Manage Books (add, edit, delete, cover upload, featured toggle)
  3. Add New Book (ISBN, publisher, and publication year are optional)
  4. Book Availability Management (update physical quantities with exact `Available`, `Partially Available`, `Borrowed`, and `Unavailable` statuses)
  5. Borrow Requests (approve, issue for 14 days, or reject)
  6. Issued Books (searchable active loans)
  7. Return Management (search by student name or book title and mark returned)
  8. Book Exchange Requests (oversight & moderation)
  9. Student Management
  10. Reports (analytics & contact messages)
  11. Logout
- **Separate Student Exchange Workflow** (`/exchange`): CSE students can list personal technical textbooks, browse/filter by CSE category, propose a swap with an offered textbook, accept/reject incoming requests (owner only), and confirm completion after the physical swap (dual confirmation).

Non-CSE general reading books from earlier iterations are preserved non-destructively in `Legacy_Books_Archive` and `Legacy_Exchange_Archive`.

BookBridge is **not officially connected** to any physical college library database.

---

## Running Locally with Flask

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Non-destructive database migration & CSE textbook seeding
python -m backend.database

# Start the Flask app
python app.py
```

### First-Time Librarian Account Setup

No credentials are hardcoded in the source code. On first launch, visit `/admin/setup` (which locks automatically once a librarian account exists), or run:

```bash
python -m backend.database --create-admin
```

You can also initialize a librarian account via environment variables: `ADMIN_INITIAL_EMAIL`, `ADMIN_INITIAL_USERNAME`, and `ADMIN_INITIAL_PASSWORD`.
