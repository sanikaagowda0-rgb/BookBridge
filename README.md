# BookBridge — CSE Digital Library & College Library Book Exchange System

BookBridge is connected directly to the physical college library. Students browse CSE books, check live physical copy counts and shelf locations, and submit borrowing requests online. Books are **not** delivered digitally—students collect and return physical copies at the designated library counter while the librarian manages every approval, handover, and return through the website.

## Tech Stack
- **Frontend**: HTML5, CSS3, JavaScript (responsive White, Navy Blue & Light Blue theme)
- **Backend**: Python **Flask** (`app.py`, `backend/`)
- **Database**: **SQLite** (`database/library.db`)

## SQLite Tables (`database/library.db`)
- `Students` — Registered student accounts (name, email, USN, department, semester, PBKDF2-SHA256 hash)
- `Books` — Catalog metadata plus physical inventory (`total_copies`, `available_copies`, `reserved_copies`, `borrowed_copies`, `shelf_location`) with CHECK constraints preventing over-borrowing
- `BorrowRequests` — Request lifecycle (`Pending`, `Approved`, `Rejected`, `Borrowed`, `Returned`, `Overdue`) with request, approval, borrow, due, and return dates
- `Librarians` — Separate secure librarian login accounts
- `BookTransactions` — Audit ledger logging every request, approval, rejection, handover, return, overdue flag, and inventory update
- `LibrarySettings` — Editable college library notice, opening hours, counter location, collection/return instructions, and standard loan period

## 10-Step Physical Lending Workflow
1. Student searches/filters CSE books and checks live available copies & shelf location.
2. Signed-in student submits a borrow request (`Pending` — does **not** decrement copies yet).
3. Librarian sees the request in `/librarian`.
4. Librarian approves (atomically reserves 1 copy inside `BEGIN IMMEDIATE`) or rejects.
5. Student visits the college library counter with their College ID.
6. Librarian verifies student identity & USN, sets borrow/due dates, and confirms physical handover.
7. Student collects the physical copy (`reserved` → `borrowed`).
8. Student returns the physical copy to the library counter.
9. Librarian marks the book as `Returned` (or it is automatically flagged `Overdue` past `due_date`).
10. Available copy count updates automatically and is logged in `BookTransactions`.

## Run Locally (Flask + SQLite)
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m backend.database --reset
python -m backend.database --create-librarian   # or open /librarian/setup once
python app.py
```
Open `http://127.0.0.1:5000`.

### Seeded Sample Lookup Emails
- `ananya.rao@cse.edu` (`1RV22CS014`) — 1 Pending request (*Let Us C*), 1 Overdue loan (*Operating System Concepts*)
- `karthik.menon@cse.edu` (`1RV22CS048`) — 1 active Borrowed loan (*Grokking Algorithms*)

Registering a new student account works immediately at `/student/register` (and pre-seeded sample records can also be claimed by registering with their email/USN).

## Project Structure
```
app.py                      # Main Flask application
backend/
  config.py                 # Env config, 12 CSE categories, default library info
  auth.py                   # PBKDF2-SHA256 hashing, CSRF, Student/Librarian decorators
  database.py               # SQLite schema, inventory helpers, overdue detection, seed data
templates/                  # Jinja2 templates (Student & Librarian portals)
static/css/style.css        # White / Navy Blue / Light Blue stylesheet
static/js/script.js         # Live /api/books search, inline confirmation modal, mobile drawer
static/images/              # Generated textbook covers & hero image
uploads/                    # Uploaded book cover images
database/library.db         # Auto-created SQLite database
preview_db.py & server.js   # Live preview bridge for environments without Flask
```
