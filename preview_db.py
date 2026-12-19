"""SQLite bridge used by server.js so the AI Studio port-3000 preview runs live
against the exact same database/library.db managed by app.py (Flask + SQLite).
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta

from backend.config import Config
from backend.database import (
    compute_availability_status,
    get_connection,
    get_library_settings,
    init_database,
    refresh_overdue_statuses,
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USN_RE = re.compile(r"^[A-Za-z0-9-]{4,20}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 600000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2:sha256:{iterations}${salt}${dk.hex()}"


def verify_password(stored_hash: str, password: str) -> bool:
    if not stored_hash or not password or stored_hash.startswith("!"):
        return False
    if stored_hash.startswith("pbkdf2:sha256:"):
        try:
            header, salt, expected_hex = stored_hash.split("$", 2)
            iterations = int(header.split(":")[2])
            dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
            return hmac.compare_digest(dk.hex(), expected_hex)
        except (ValueError, IndexError):
            return False
    try:
        from werkzeug.security import check_password_hash
        return check_password_hash(stored_hash, password)
    except ImportError:
        return False


def parse_iso_date(raw: str, fallback: str) -> str:
    raw = str(raw or "").strip()
    if DATE_RE.match(raw):
        try:
            datetime.strptime(raw, "%Y-%m-%d")
            return raw
        except ValueError:
            pass
    return fallback


def rlist(rows):
    return [dict(r) for r in rows]


def handle(payload: dict) -> dict:
    if not os.path.exists(Config.DATABASE_PATH):
        init_database(reset=False)
    action = payload.get("action", "")
    conn = get_connection()
    try:
        refresh_overdue_statuses(conn)
        has_librarian = conn.execute("SELECT 1 FROM Librarians LIMIT 1").fetchone() is not None
        settings = get_library_settings(conn)

        if action == "get_context":
            sid = payload.get("student_id")
            lid = payload.get("librarian_id")
            student = conn.execute(
                "SELECT student_id, full_name, email, usn, department, semester, created_at FROM Students WHERE student_id = ?",
                (sid,),
            ).fetchone() if sid else None
            librarian = conn.execute(
                "SELECT librarian_id, full_name, email, staff_id, created_at FROM Librarians WHERE librarian_id = ?",
                (lid,),
            ).fetchone() if lid else None
            return {
                "ok": True,
                "student": dict(student) if student else None,
                "librarian": dict(librarian) if librarian else None,
                "has_librarian": has_librarian,
                "library_info": settings,
            }

        if action == "home":
            featured = rlist(conn.execute("SELECT * FROM Books WHERE is_featured = 1 ORDER BY book_id ASC LIMIT 8").fetchall())
            if len(featured) < 8:
                featured = rlist(conn.execute("SELECT * FROM Books ORDER BY book_id ASC LIMIT 8").fetchall())
            recent = rlist(conn.execute("SELECT * FROM Books ORDER BY book_id DESC LIMIT 4").fetchall())
            counts = dict(conn.execute("SELECT category, COUNT(*) FROM Books GROUP BY category").fetchall())
            return {
                "ok": True,
                "featured_books": featured,
                "recent_books": recent,
                "category_counts": counts,
                "total_books": conn.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                "total_copies": conn.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
                "available_copies": conn.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0],
                "total_requests": conn.execute("SELECT COUNT(*) FROM BorrowRequests").fetchone()[0],
                "library_info": settings,
            }

        if action == "list_books":
            q = str(payload.get("q", "")).strip()
            cat = str(payload.get("category", "")).strip()
            avail = str(payload.get("availability", "")).strip()
            sort = str(payload.get("sort", "az")).strip()
            clauses, params = [], []
            if q:
                like = f"%{q}%"
                clauses.append("(title LIKE ? OR author LIKE ? OR category LIKE ? OR shelf_location LIKE ?)")
                params.extend([like, like, like, like])
            if cat and cat.lower() != "all":
                clauses.append("LOWER(category) = LOWER(?)")
                params.append(cat)
            if avail in ("Available", "Borrowed", "Unavailable"):
                clauses.append("availability_status = ?")
                params.append(avail)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            order_map = {
                "az": "title ASC",
                "za": "title DESC",
                "newest": "book_id DESC",
                "year": "COALESCE(publication_year, 0) DESC, title ASC",
                "available": "available_copies DESC, title ASC",
            }
            books = rlist(conn.execute(f"SELECT * FROM Books {where_sql} ORDER BY {order_map.get(sort, 'title ASC')}", params).fetchall())
            return {"ok": True, "books": books}

        if action == "book_details":
            bid = int(payload.get("book_id", 0))
            sid = payload.get("student_id")
            book = conn.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not book:
                return {"ok": False, "code": 404, "error": "Book not found."}
            related = rlist(conn.execute(
                "SELECT * FROM Books WHERE category = ? AND book_id != ? ORDER BY title ASC LIMIT 4",
                (book["category"], bid),
            ).fetchall())
            active_req = None
            if sid:
                r = conn.execute(
                    "SELECT * FROM BorrowRequests WHERE book_id = ? AND student_id = ? AND status IN ('Pending','Approved','Borrowed','Overdue') ORDER BY request_id DESC LIMIT 1",
                    (bid, sid),
                ).fetchone()
                if r:
                    active_req = dict(r)
            return {"ok": True, "book": dict(book), "related_books": related, "active_request": active_req}

        # --- Student Auth & Dashboard ---
        if action == "student_register":
            name = str(payload.get("full_name", "")).strip()
            email = str(payload.get("email", "")).strip().lower()
            usn = str(payload.get("usn", "")).strip().upper()
            dept = str(payload.get("department", "CSE")).strip()[:60] or "CSE"
            sem = str(payload.get("semester", "1st Sem")).strip()[:20] or "1st Sem"
            pw = str(payload.get("password", ""))
            confirm = str(payload.get("confirm_password", ""))
            if len(name) < 2 or not EMAIL_RE.match(email) or not USN_RE.match(usn) or len(pw) < 8 or pw != confirm:
                return {"ok": False, "error": "Enter valid name, email, USN, and matching passwords (min 8 chars)."}
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT student_id, password_hash FROM Students WHERE email = ? OR usn = ? LIMIT 1", (email, usn)).fetchone()
            if existing:
                if existing["password_hash"] == "!CLAIM_REQUIRED":
                    conn.execute(
                        "UPDATE Students SET full_name=?, email=?, usn=?, department=?, semester=?, password_hash=? WHERE student_id=?",
                        (name[:120], email[:160], usn[:20], dept, sem, hash_password(pw), existing["student_id"]),
                    )
                    sid = existing["student_id"]
                else:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": "A student account with that email or USN is already registered."}
            else:
                sid = conn.execute(
                    "INSERT INTO Students (full_name, email, usn, department, semester, password_hash) VALUES (?, ?, ?, ?, ?, ?)",
                    (name[:120], email[:160], usn[:20], dept, sem, hash_password(pw)),
                ).lastrowid
            conn.execute("COMMIT")
            return {"ok": True, "student_id": sid, "full_name": name}

        if action == "student_login":
            ident = str(payload.get("email", "")).strip().lower()
            pw = str(payload.get("password", ""))
            row = conn.execute("SELECT * FROM Students WHERE LOWER(email) = ? OR LOWER(usn) = ? LIMIT 1", (ident, ident)).fetchone()
            if not row or not verify_password(row["password_hash"], pw):
                return {"ok": False, "error": "Invalid student email/USN or password."}
            return {"ok": True, "student": {"student_id": row["student_id"], "full_name": row["full_name"], "email": row["email"], "usn": row["usn"]}}

        if action == "student_dashboard":
            sid = int(payload.get("student_id", 0))
            reqs = rlist(conn.execute(
                """
                SELECT br.*, b.title, b.author, b.category, b.shelf_location, b.available_copies, b.total_copies
                FROM BorrowRequests br JOIN Books b ON b.book_id = br.book_id
                WHERE br.student_id = ?
                ORDER BY br.request_id DESC
                """,
                (sid,),
            ).fetchall())
            return {"ok": True, "requests": reqs}

        if action == "borrow_request":
            sid = int(payload.get("student_id", 0) or 0)
            bid = int(payload.get("book_id", 0))
            notes = str(payload.get("notes", "")).strip()[:500]
            if not sid:
                return {"ok": False, "auth_required": True, "error": "Please sign in as a student to submit a borrow request."}
            student = conn.execute("SELECT * FROM Students WHERE student_id = ?", (sid,)).fetchone()
            if not student:
                return {"ok": False, "auth_required": True, "error": "Student session expired. Please sign in again."}

            conn.execute("BEGIN IMMEDIATE")
            book = conn.execute("SELECT book_id, title, available_copies FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not book or int(book["available_copies"]) <= 0:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": "Sorry, no physical copies are currently available to request."}
            dup = conn.execute(
                "SELECT request_id, status FROM BorrowRequests WHERE book_id = ? AND student_id = ? AND status IN ('Pending','Approved','Borrowed','Overdue') LIMIT 1",
                (bid, sid),
            ).fetchone()
            if dup:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": f"You already have an active request (#{dup['request_id']} — {dup['status']}) for this book."}
            req_date = datetime.now().strftime("%Y-%m-%d")
            rid = conn.execute(
                """
                INSERT INTO BorrowRequests (book_id, student_id, student_name, student_email, usn, request_date, status, notes)
                VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?)
                """,
                (bid, sid, student["full_name"], student["email"], student["usn"], req_date, notes),
            ).lastrowid
            conn.execute(
                "INSERT INTO BookTransactions (request_id, book_id, student_id, action_type, notes) VALUES (?, ?, ?, 'Requested', ?)",
                (rid, bid, sid, f"Online request submitted by {student['usn']} (pending librarian approval)."),
            )
            conn.execute("COMMIT")
            return {"ok": True, "request_id": rid, "message": f"Borrow request #{rid} submitted for '{book['title']}'. Wait for librarian approval before visiting the counter."}

        if action == "my_books":
            email = str(payload.get("email", "")).strip().lower()
            if not email:
                return {"ok": True, "requests": []}
            if not EMAIL_RE.match(email):
                return {"ok": False, "error": "Please enter a valid student email address.", "requests": []}
            rows = rlist(conn.execute(
                """
                SELECT br.*, b.title, b.author, b.category, b.shelf_location
                FROM BorrowRequests br JOIN Books b ON b.book_id = br.book_id
                WHERE LOWER(br.student_email) = LOWER(?)
                ORDER BY br.request_id DESC
                """,
                (email,),
            ).fetchall())
            return {"ok": True, "requests": rows}

        if action == "about":
            return {
                "ok": True,
                "stats": {
                    "total_books": conn.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                    "total_copies": conn.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
                    "total_categories": len(Config.CATEGORIES),
                    "total_students": conn.execute("SELECT COUNT(*) FROM Students").fetchone()[0],
                    "total_requests": conn.execute("SELECT COUNT(*) FROM BorrowRequests").fetchone()[0],
                },
            }

        # --- Librarian Auth & Console ---
        if action == "librarian_setup":
            name = str(payload.get("full_name", "")).strip()
            email = str(payload.get("email", "")).strip().lower()
            staff_id = str(payload.get("staff_id", "LIB-01")).strip().upper()[:24] or "LIB-01"
            pw = str(payload.get("password", ""))
            confirm = str(payload.get("confirm_password", ""))
            if len(name) < 2 or not EMAIL_RE.match(email) or len(pw) < 8 or pw != confirm:
                return {"ok": False, "error": "Enter a valid name, email, and matching passwords (min 8 chars)."}
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM Librarians LIMIT 1").fetchone():
                conn.execute("ROLLBACK")
                return {"ok": False, "error": "Librarian setup is already complete."}
            lid = conn.execute(
                "INSERT INTO Librarians (full_name, email, staff_id, password_hash) VALUES (?, ?, ?, ?)",
                (name[:120], email[:160], staff_id, hash_password(pw)),
            ).lastrowid
            conn.execute("COMMIT")
            return {"ok": True, "librarian_id": lid}

        if action == "librarian_login":
            email = str(payload.get("email", "")).strip().lower()
            pw = str(payload.get("password", ""))
            row = conn.execute("SELECT * FROM Librarians WHERE email = ?", (email,)).fetchone()
            if not row or not verify_password(row["password_hash"], pw):
                return {"ok": False, "error": "Invalid librarian email or password."}
            return {"ok": True, "librarian": {"librarian_id": row["librarian_id"], "full_name": row["full_name"], "email": row["email"], "staff_id": row["staff_id"]}}

        if action == "librarian_data":
            edit_id = int(payload.get("edit_book", 0) or 0)
            st_filter = str(payload.get("status_filter", "")).strip()
            edit_book = conn.execute("SELECT * FROM Books WHERE book_id = ?", (edit_id,)).fetchone() if edit_id else None
            where_sql, params = ("WHERE br.status = ?", [st_filter]) if st_filter in Config.BORROW_STATUSES else ("", [])
            today_iso = datetime.now().strftime("%Y-%m-%d")
            default_due = (datetime.now() + timedelta(days=int(settings.get("loan_duration_days") or 14))).strftime("%Y-%m-%d")
            return {
                "ok": True,
                "today_iso": today_iso,
                "default_due": default_due,
                "edit_book": dict(edit_book) if edit_book else None,
                "stats": {
                    "total_books": conn.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                    "total_copies": conn.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
                    "available_copies": conn.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0],
                    "borrowed_copies": conn.execute("SELECT COALESCE(SUM(borrowed_copies), 0) FROM Books").fetchone()[0],
                    "pending_requests": conn.execute("SELECT COUNT(*) FROM BorrowRequests WHERE status = 'Pending'").fetchone()[0],
                    "overdue_books": conn.execute("SELECT COUNT(*) FROM BorrowRequests WHERE status = 'Overdue'").fetchone()[0],
                },
                "books": rlist(conn.execute("SELECT * FROM Books ORDER BY book_id DESC").fetchall()),
                "requests": rlist(conn.execute(
                    f"""
                    SELECT br.*, b.title, b.author, b.category, b.shelf_location,
                           b.available_copies, b.reserved_copies, b.borrowed_copies, b.total_copies
                    FROM BorrowRequests br JOIN Books b ON b.book_id = br.book_id
                    {where_sql}
                    ORDER BY CASE br.status
                        WHEN 'Overdue' THEN 0 WHEN 'Pending' THEN 1 WHEN 'Approved' THEN 2
                        WHEN 'Borrowed' THEN 3 WHEN 'Returned' THEN 4 ELSE 5
                    END, br.request_id DESC
                    """,
                    params,
                ).fetchall()),
                "transactions": rlist(conn.execute(
                    """
                    SELECT tx.*, b.title, b.shelf_location,
                           s.full_name AS student_name, s.usn AS student_usn,
                           l.full_name AS librarian_name
                    FROM BookTransactions tx
                    JOIN Books b ON b.book_id = tx.book_id
                    LEFT JOIN Students s ON s.student_id = tx.student_id
                    LEFT JOIN Librarians l ON l.librarian_id = tx.librarian_id
                    ORDER BY tx.transaction_id DESC LIMIT 120
                    """
                ).fetchall()),
                "students": rlist(conn.execute(
                    """
                    SELECT s.*,
                           (SELECT COUNT(*) FROM BorrowRequests br WHERE br.student_id = s.student_id) AS request_count,
                           (SELECT COUNT(*) FROM BorrowRequests br WHERE br.student_id = s.student_id AND br.status IN ('Borrowed','Overdue')) AS active_loans
                    FROM Students s ORDER BY s.student_id DESC
                    """
                ).fetchall()),
                "library_info": settings,
            }

        if action == "librarian_add_book":
            lid = payload.get("librarian_id")
            title = str(payload.get("title", "")).strip()
            author = str(payload.get("author", "")).strip()
            category = str(payload.get("category", "")).strip()
            desc = str(payload.get("description", "")).strip()
            publisher = str(payload.get("publisher", "")).strip() or "Academic Press"
            yr = str(payload.get("publication_year", "")).strip()
            isbn = str(payload.get("isbn", "")).strip() or None
            shelf = str(payload.get("shelf_location", "CSE-A1")).strip().upper()[:40] or "CSE-A1"
            tc_raw = str(payload.get("total_copies", "3")).strip()
            total_copies = int(tc_raw) if tc_raw.isdigit() else 3
            feat = 1 if str(payload.get("is_featured", "")) == "1" else 0
            if not title or not author or not category or not desc:
                return {"ok": False, "error": "Title, author, category, and description are required."}
            st = compute_availability_status(total_copies, total_copies, 0, 0)
            bid = conn.execute(
                """
                INSERT INTO Books (title, author, category, description, publisher, publication_year, isbn, cover_image,
                    total_copies, available_copies, reserved_copies, borrowed_copies, shelf_location, availability_status, is_featured)
                VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, 0, 0, ?, ?, ?)
                """,
                (title[:180], author[:140], category[:80], desc[:1500], publisher[:120],
                 int(yr) if yr.isdigit() else None, isbn, total_copies, total_copies, shelf, st, feat),
            ).lastrowid
            conn.execute(
                "INSERT INTO BookTransactions (book_id, librarian_id, action_type, notes) VALUES (?, ?, 'Inventory Updated', ?)",
                (bid, lid, f"Added {total_copies} physical copies at shelf {shelf}."),
            )
            return {"ok": True, "book_id": bid, "message": f"Added '{title}' ({total_copies} copies, shelf {shelf})."}

        if action == "librarian_edit_book":
            lid = payload.get("librarian_id")
            bid = int(payload.get("book_id", 0))
            ex = conn.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not ex:
                return {"ok": False, "error": "Book not found."}
            title = str(payload.get("title", "")).strip()
            author = str(payload.get("author", "")).strip()
            category = str(payload.get("category", "")).strip()
            desc = str(payload.get("description", "")).strip()
            publisher = str(payload.get("publisher", "")).strip() or "Academic Press"
            yr = str(payload.get("publication_year", "")).strip()
            isbn = str(payload.get("isbn", "")).strip() or None
            shelf = str(payload.get("shelf_location", ex["shelf_location"])).strip().upper()[:40] or ex["shelf_location"]
            tc_raw = str(payload.get("total_copies", ex["total_copies"])).strip()
            new_total = int(tc_raw) if tc_raw.isdigit() else int(ex["total_copies"])
            committed = int(ex["reserved_copies"]) + int(ex["borrowed_copies"])
            if not title or not author or not category or not desc:
                return {"ok": False, "error": "Title, author, category, and description are required."}
            if new_total < committed:
                return {"ok": False, "error": f"Total copies cannot be less than {committed} (currently reserved/borrowed)."}
            new_avail = new_total - committed
            st = compute_availability_status(new_avail, new_total, ex["reserved_copies"], ex["borrowed_copies"])
            feat = 1 if str(payload.get("is_featured", "")) == "1" else 0
            conn.execute(
                """
                UPDATE Books SET title=?, author=?, category=?, description=?, publisher=?, publication_year=?, isbn=?,
                    shelf_location=?, total_copies=?, available_copies=?, availability_status=?, is_featured=?
                WHERE book_id=?
                """,
                (title[:180], author[:140], category[:80], desc[:1500], publisher[:120],
                 int(yr) if yr.isdigit() else None, isbn, shelf, new_total, new_avail, st, feat, bid),
            )
            conn.execute(
                "INSERT INTO BookTransactions (book_id, librarian_id, action_type, notes) VALUES (?, ?, 'Inventory Updated', ?)",
                (bid, lid, f"Updated book & quantity {ex['total_copies']} -> {new_total}, shelf {shelf}."),
            )
            return {"ok": True, "message": f"Updated '{title}' ({new_avail}/{new_total} available)."}

        if action == "librarian_inventory":
            lid = payload.get("librarian_id")
            bid = int(payload.get("book_id", 0))
            tc_raw = str(payload.get("total_copies", "")).strip()
            shelf = str(payload.get("shelf_location", "")).strip().upper()[:40]
            conn.execute("BEGIN IMMEDIATE")
            ex = conn.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not ex:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": "Book not found."}
            new_total = int(tc_raw) if tc_raw.isdigit() else int(ex["total_copies"])
            committed = int(ex["reserved_copies"]) + int(ex["borrowed_copies"])
            if new_total < committed:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": f"Cannot set total copies below {committed} (currently reserved/borrowed)."}
            new_avail = new_total - committed
            new_shelf = shelf or ex["shelf_location"]
            st = compute_availability_status(new_avail, new_total, ex["reserved_copies"], ex["borrowed_copies"])
            conn.execute(
                "UPDATE Books SET total_copies=?, available_copies=?, shelf_location=?, availability_status=? WHERE book_id=?",
                (new_total, new_avail, new_shelf, st, bid),
            )
            conn.execute(
                "INSERT INTO BookTransactions (book_id, librarian_id, action_type, notes) VALUES (?, ?, 'Inventory Updated', ?)",
                (bid, lid, f"Quantity {ex['total_copies']} -> {new_total} (avail {new_avail}), shelf {new_shelf}."),
            )
            conn.execute("COMMIT")
            return {"ok": True, "message": f"Updated '{ex['title']}' ({new_avail}/{new_total} available, shelf {new_shelf})."}

        if action == "librarian_delete_book":
            bid = int(payload.get("book_id", 0))
            ex = conn.execute("SELECT title, reserved_copies, borrowed_copies FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not ex:
                return {"ok": False, "error": "Book not found."}
            if (int(ex["reserved_copies"]) + int(ex["borrowed_copies"])) > 0:
                return {"ok": False, "error": f"Cannot delete '{ex['title']}' while copies are reserved or borrowed."}
            conn.execute("DELETE FROM Books WHERE book_id = ?", (bid,))
            return {"ok": True, "message": f"Deleted '{ex['title']}' from catalog."}

        if action == "librarian_request_status":
            lid = payload.get("librarian_id")
            rid = int(payload.get("request_id", 0))
            op = str(payload.get("op", "")).strip().lower()
            if op == "borrow":
                op = "handover"
            note = str(payload.get("librarian_notes", "")).strip()[:400]
            default_days = int(settings.get("loan_duration_days") or 14)
            now = datetime.now()
            today_iso = now.strftime("%Y-%m-%d")
            default_due = (now + timedelta(days=default_days)).strftime("%Y-%m-%d")

            conn.execute("BEGIN IMMEDIATE")
            req = conn.execute(
                """
                SELECT br.*, b.title, b.total_copies, b.available_copies, b.reserved_copies, b.borrowed_copies
                FROM BorrowRequests br JOIN Books b ON b.book_id = br.book_id
                WHERE br.request_id = ?
                """,
                (rid,),
            ).fetchone()
            if not req:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": "Request not found."}

            bid = req["book_id"]
            avail, resv, brwd, total = int(req["available_copies"]), int(req["reserved_copies"]), int(req["borrowed_copies"]), int(req["total_copies"])
            cur_st = req["status"]

            if op == "approve":
                if cur_st != "Pending":
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": f"Only Pending requests can be approved (current: {cur_st})."}
                if avail <= 0:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": f"Cannot approve: 0 physical copies of '{req['title']}' are available."}
                new_avail, new_resv = avail - 1, resv + 1
                bst = compute_availability_status(new_avail, total, new_resv, brwd)
                conn.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
                conn.execute("UPDATE BorrowRequests SET status='Approved', approved_date=?, librarian_notes=? WHERE request_id=?", (today_iso, note or "Approved for physical counter collection.", rid))
                conn.execute(
                    "INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes) VALUES (?, ?, ?, ?, 'Approved', ?)",
                    (rid, bid, req["student_id"], lid, note or f"1 copy reserved for {req['usn']} ({new_avail}/{total} left)."),
                )
                msg = f"Approved request #{rid}. 1 copy reserved ({new_avail}/{total} available)."

            elif op == "reject":
                if cur_st not in ("Pending", "Approved"):
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": f"Cannot reject a {cur_st} request."}
                if cur_st == "Approved" and resv > 0:
                    new_resv = resv - 1
                    new_avail = min(total, avail + 1)
                    bst = compute_availability_status(new_avail, total, new_resv, brwd)
                    conn.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
                conn.execute("UPDATE BorrowRequests SET status='Rejected', librarian_notes=? WHERE request_id=?", (note or "Request rejected by librarian.", rid))
                conn.execute(
                    "INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes) VALUES (?, ?, ?, ?, 'Rejected', ?)",
                    (rid, bid, req["student_id"], lid, note or "Request rejected; reserved copy (if any) returned to shelf."),
                )
                msg = f"Rejected request #{rid}."

            elif op == "handover":
                if cur_st != "Approved":
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": "Approve the request before confirming physical handover."}
                if resv <= 0:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": "No reserved copy available for handover."}
                bdate = parse_iso_date(payload.get("borrow_date", ""), today_iso)
                ddate = parse_iso_date(payload.get("due_date", ""), default_due)
                if ddate < bdate:
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": "Return due date cannot be before borrowing date."}
                new_resv, new_brwd = resv - 1, brwd + 1
                bst = compute_availability_status(avail, total, new_resv, new_brwd)
                conn.execute("UPDATE Books SET reserved_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_resv, new_brwd, bst, bid))
                conn.execute("UPDATE BorrowRequests SET status='Borrowed', borrow_date=?, due_date=?, librarian_notes=? WHERE request_id=?", (bdate, ddate, note or "Student ID verified; physical copy handed over.", rid))
                conn.execute(
                    "INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, borrow_date, due_date, notes) VALUES (?, ?, ?, ?, 'Handed Over', ?, ?, ?)",
                    (rid, bid, req["student_id"], lid, bdate, ddate, note or f"Physical handover confirmed for {req['usn']}."),
                )
                msg = f"Confirmed physical handover of '{req['title']}' (due {ddate})."

            elif op == "return":
                if cur_st not in ("Borrowed", "Overdue"):
                    conn.execute("ROLLBACK")
                    return {"ok": False, "error": f"Only Borrowed or Overdue books can be marked returned (current: {cur_st})."}
                rdate = parse_iso_date(payload.get("return_date", ""), today_iso)
                new_brwd = max(0, brwd - 1)
                new_avail = min(total - resv - new_brwd, avail + 1)
                bst = compute_availability_status(new_avail, total, resv, new_brwd)
                conn.execute("UPDATE Books SET available_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_brwd, bst, bid))
                conn.execute("UPDATE BorrowRequests SET status='Returned', return_date=?, librarian_notes=? WHERE request_id=?", (rdate, note or "Physical copy returned and inspected at counter.", rid))
                conn.execute(
                    "INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, borrow_date, due_date, return_date, notes) VALUES (?, ?, ?, ?, 'Returned', ?, ?, ?, ?)",
                    (rid, bid, req["student_id"], lid, req["borrow_date"], req["due_date"], rdate, note or f"Returned physically ({new_avail}/{total} available)."),
                )
                msg = f"Marked '{req['title']}' as Returned. Available copies: {new_avail}/{total}."
            else:
                conn.execute("ROLLBACK")
                return {"ok": False, "error": "Invalid action."}

            conn.execute("COMMIT")
            return {"ok": True, "message": msg}

        if action == "librarian_settings":
            banner = str(payload.get("banner_text", "")).strip()[:600]
            hours = str(payload.get("opening_hours", "")).strip()[:240]
            counter = str(payload.get("counter_location", "")).strip()[:240]
            coll = str(payload.get("collection_instructions", "")).strip()[:1000]
            ret = str(payload.get("return_instructions", "")).strip()[:1000]
            email = str(payload.get("contact_email", "")).strip().lower()[:160]
            ld_raw = str(payload.get("loan_duration_days", "14")).strip()
            ld = max(1, min(90, int(ld_raw) if ld_raw.isdigit() else 14))
            if not banner or not hours or not counter:
                return {"ok": False, "error": "Library notice, opening hours, and counter location are required."}
            conn.execute(
                """
                UPDATE LibrarySettings SET banner_text=?, opening_hours=?, counter_location=?,
                    collection_instructions=?, return_instructions=?, contact_email=?, loan_duration_days=?, updated_at=datetime('now')
                WHERE setting_id = 1
                """,
                (banner, hours, counter, coll, ret, email, ld),
            )
            return {"ok": True, "message": "Updated physical college library collection information."}

        return {"ok": False, "error": f"Unknown action: {action}"}
    finally:
        conn.close()


if __name__ == "__main__":
    print(json.dumps(handle(json.loads(sys.stdin.read() or "{}"))))
