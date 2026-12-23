"""SQLite CLI bridge used by server.js to mirror the BookBridge CSE Flask backend."""

import base64
import contextlib
import json
import os
import re
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta

from backend.auth import (
    hash_password,
    is_allowed_student_email,
    verify_password,
)
from backend.config import Config
from backend.database import compute_availability_status, get_connection, init_database
from backend.mailer import is_smtp_configured, send_approval_email, send_lost_report_response_email
from backend.notifications import (
    clear_future_reminders_for_borrowing,
    create_notification,
    sync_due_date_notifications,
)

with contextlib.redirect_stdout(sys.stderr):
    init_database()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,40}$")

COVER_PALETTES = [
    ("#1B4332", "#F4EFE2"),
    ("#264638", "#EFE9D8"),
    ("#2F5241", "#F5F0E3"),
    ("#3D4B3B", "#F2ECDF"),
    ("#5C4B2C", "#F6F1E6"),
    ("#2B3A32", "#EDE6D4"),
]


def row_to_dict(row):
    return dict(row) if row is not None else None


def rows_to_list(rows):
    return [dict(r) for r in rows]


def cover_url_for(image_path: str) -> str:
    if not image_path:
        return ""
    cleaned = image_path.strip().lstrip("/")
    if cleaned.startswith("static/") or cleaned.startswith("uploads/"):
        return f"/{cleaned}"
    return ""


def cover_palette(seed_text: str) -> dict:
    total = sum(ord(ch) for ch in (seed_text or "BookBridge"))
    bg, ink = COVER_PALETTES[total % len(COVER_PALETTES)]
    return {"bg": bg, "ink": ink}


def save_upload_b64(filename: str, b64_data: str) -> str:
    if not filename or not b64_data:
        return ""
    ext = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if ext not in Config.ALLOWED_EXTENSIONS:
        raise ValueError("Only PNG, JPG, JPEG, or WEBP images are allowed.")
    raw = base64.b64decode(b64_data)
    if len(raw) > Config.MAX_CONTENT_LENGTH:
        raise ValueError("Uploaded images must be 5 MB or smaller.")
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    unique_name = f"{uuid.uuid4().hex}.{ext}"
    root = os.path.realpath(Config.UPLOAD_FOLDER)
    dest = os.path.realpath(os.path.join(root, unique_name))
    if not dest.startswith(root + os.sep):
        raise ValueError("Invalid upload path.")
    with open(dest, "wb") as fh:
        fh.write(raw)
    return f"uploads/{unique_name}"


def compute_category_counts(db: sqlite3.Connection) -> dict:
    raw = db.execute("SELECT category, COUNT(*) FROM Books GROUP BY category").fetchall()
    counts = {c: 0 for c in Config.CATEGORIES}
    for cat, cnt in raw:
        if cat in counts:
            counts[cat] += cnt
    return counts


def parse_duration(raw_val, default=None):
    if default is None:
        default = Config.LOAN_DURATION_DAYS
    s = str(raw_val if raw_val is not None else default).strip()
    if s.isdigit() and int(s) in Config.ALLOWED_DURATIONS:
        return int(s)
    return None


def enrich_book_row(r):
    d = dict(r)
    pal = cover_palette(d["title"])
    d["cover_url"] = cover_url_for(d.get("cover_image", ""))
    d["palette_bg"] = pal["bg"]
    d["palette_ink"] = pal["ink"]
    d["detail_url"] = f"/books/{d['book_id']}"
    d["borrow_url"] = f"/books/{d['book_id']}"
    return d


def query_books(db: sqlite3.Connection, search="", category="", availability="", sort="az"):
    clauses, params = [], []
    if search:
        like = f"%{search}%"
        if search.isdigit():
            clauses.append("(book_id = ? OR title LIKE ? OR author LIKE ? OR category LIKE ?)")
            params.extend([int(search), like, like, like])
        else:
            clauses.append("(title LIKE ? OR author LIKE ? OR category LIKE ?)")
            params.extend([like, like, like])
    if category and category.lower() != "all":
        clauses.append("LOWER(category) = LOWER(?)")
        params.append(category)
    if availability in Config.AVAILABILITY_STATUSES:
        clauses.append("availability_status = ?")
        params.append(availability)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_map = {
        "az": "title ASC",
        "za": "title DESC",
        "id": "book_id ASC",
        "newest": "book_id DESC",
        "year": "COALESCE(publication_year, 0) DESC, title ASC",
    }
    rows = db.execute(
        f"SELECT * FROM Books {where_sql} ORDER BY {order_map.get(sort, 'title ASC')}",
        params,
    ).fetchall()
    return [enrich_book_row(r) for r in rows]


def admin_exists(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM Users WHERE role = 'admin' LIMIT 1").fetchone() is not None


def _compute_overdue_flag(due_date: str, today_iso: str):
    if not due_date:
        return False, 0
    try:
        due_dt = datetime.strptime(due_date[:10], "%Y-%m-%d").date()
        today_dt = datetime.strptime(today_iso, "%Y-%m-%d").date()
        delta = (today_dt - due_dt).days
        return delta > 0, max(0, delta)
    except ValueError:
        return False, 0


def _collection_info() -> dict:
    return {
        "location": Config.COLLECTION_LOCATION,
        "location_line": Config.COLLECTION_LOCATION_LINE,
        "timings": Config.COLLECTION_TIMINGS,
        "timings_line": Config.COLLECTION_TIMINGS_LINE,
    }


def _assert_active_student(db: sqlite3.Connection, uid):
    if not uid:
        return None, {"ok": False, "status": 401, "message": "Please sign in with your Cambridge student account."}
    user = db.execute(
        "SELECT user_id, full_name, email, role FROM Users WHERE user_id = ?",
        (int(uid),),
    ).fetchone()
    if not user:
        return None, {"ok": False, "status": 401, "message": "Session expired. Please sign in again."}
    if user["role"] != "user":
        return None, {
            "ok": False,
            "status": 403,
            "message": "This action is reserved for students. Please log out of the librarian account first.",
        }
    if not is_allowed_student_email(user["email"]):
        return None, {
            "ok": False,
            "status": 403,
            "access_restricted": True,
            "message": Config.ACCESS_RESTRICTED_MESSAGE,
        }
    return user, None


def handle(action: str, payload: dict):
    db = get_connection()
    try:
        if action == "meta":
            return {
                "categories": Config.CATEGORIES,
                "conditions": list(Config.BOOK_CONDITIONS),
                "availability_statuses": list(Config.AVAILABILITY_STATUSES),
                "allowed_durations": list(Config.ALLOWED_DURATIONS),
                "extension_day_options": list(Config.EXTENSION_DAY_OPTIONS),
                "max_extension_days": Config.MAX_EXTENSION_DAYS,
                "lost_report_statuses": list(Config.LOST_REPORT_STATUSES),
                "allowed_student_domain": Config.ALLOWED_STUDENT_DOMAIN,
                "collection": _collection_info(),
                "smtp_configured": is_smtp_configured(),
                "has_admin": admin_exists(db),
            }

        if action == "sync_notifications":
            created = sync_due_date_notifications(db)
            return {"ok": True, "created": created}

        if action == "get_user":
            uid = payload.get("user_id")
            if not uid:
                return {"user": None, "has_admin": admin_exists(db)}
            row = db.execute(
                "SELECT user_id, full_name, email, username, phone, role, created_at FROM Users WHERE user_id = ?",
                (int(uid),),
            ).fetchone()
            return {"user": row_to_dict(row), "has_admin": admin_exists(db)}

        if action == "home":
            featured = db.execute(
                "SELECT * FROM Books WHERE is_featured = 1 ORDER BY title ASC LIMIT 8"
            ).fetchall()
            if len(featured) < 8:
                featured = db.execute("SELECT * FROM Books ORDER BY book_id ASC LIMIT 8").fetchall()
            featured_list = [enrich_book_row(r) for r in featured]
            exchanges = rows_to_list(db.execute(
                """
                SELECT el.*, u.full_name AS owner_name
                FROM Exchange_Listings el
                JOIN Users u ON u.user_id = el.user_id
                WHERE el.status = 'Available'
                ORDER BY el.listing_id DESC LIMIT 4
                """
            ).fetchall())
            stats = {
                "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
                "available_books": db.execute("SELECT COUNT(*) FROM Books WHERE available_copies > 0").fetchone()[0],
                "successful_exchanges": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Completed'").fetchone()[0],
            }
            return {
                "featured_books": featured_list,
                "recent_exchanges": exchanges,
                "category_counts": compute_category_counts(db),
                "stats": stats,
                "categories": Config.CATEGORIES,
                "collection": _collection_info(),
                "has_admin": admin_exists(db),
            }

        if action == "categories_meta":
            return {
                "categories": Config.CATEGORIES,
                "category_counts": compute_category_counts(db),
                "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                "available_books": db.execute("SELECT COUNT(*) FROM Books WHERE available_copies > 0").fetchone()[0],
            }

        if action == "list_books":
            books = query_books(
                db,
                search=(payload.get("q") or "").strip(),
                category=(payload.get("category") or "").strip(),
                availability=(payload.get("availability") or "").strip(),
                sort=(payload.get("sort") or "az").strip(),
            )
            return {
                "count": len(books),
                "books": books,
                "categories": Config.CATEGORIES,
                "availability_statuses": list(Config.AVAILABILITY_STATUSES),
            }

        if action == "available_books":
            books = [
                enrich_book_row(r)
                for r in db.execute(
                    "SELECT * FROM Books ORDER BY CASE WHEN available_copies > 0 THEN 0 ELSE 1 END, title ASC"
                ).fetchall()
            ]
            return {
                "books": books,
                "allowed_durations": list(Config.ALLOWED_DURATIONS),
                "collection": _collection_info(),
            }

        if action == "book_details":
            bid = int(payload["book_id"])
            book = row_to_dict(db.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone())
            if not book:
                return {"error": "not_found", "status": 404}
            book = enrich_book_row(book)
            related = [
                enrich_book_row(r)
                for r in db.execute(
                    "SELECT * FROM Books WHERE category = ? AND book_id != ? ORDER BY title ASC LIMIT 4",
                    (book["category"], bid),
                ).fetchall()
            ]
            active_borrowing = None
            uid = payload.get("user_id")
            if uid:
                active_borrowing = row_to_dict(db.execute(
                    """
                    SELECT * FROM Borrowings
                    WHERE book_id = ? AND user_id = ? AND status IN ('Pending', 'Approved', 'Issued', 'Borrowed')
                    ORDER BY borrowing_id DESC LIMIT 1
                    """,
                    (bid, int(uid)),
                ).fetchone())
            return {
                "book": book,
                "related_books": related,
                "active_borrowing": active_borrowing,
                "allowed_durations": list(Config.ALLOWED_DURATIONS),
                "collection": _collection_info(),
            }

        if action == "borrow_book":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            bid_raw = str(payload.get("book_id") or "").strip()
            if not bid_raw.isdigit():
                return {"ok": False, "status": 400, "message": "Please select a valid CSE textbook."}
            bid = int(bid_raw)
            duration_days = parse_duration(payload.get("duration_days"))
            if duration_days is None:
                return {
                    "ok": False,
                    "status": 400,
                    "message": "Please select a valid borrowing duration (7, 14, 21, or 30 days).",
                }
            notes = (payload.get("notes") or "").strip()[:400]
            db.execute("BEGIN IMMEDIATE")
            book = db.execute(
                "SELECT book_id, title, available_copies, availability_status FROM Books WHERE book_id = ?",
                (bid,),
            ).fetchone()
            if not book:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Textbook not found."}
            if int(book["available_copies"]) <= 0:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "Sorry, no physical copies are currently available."}
            dup = db.execute(
                """
                SELECT borrowing_id, status FROM Borrowings
                WHERE book_id = ? AND user_id = ? AND status IN ('Pending', 'Approved', 'Issued', 'Borrowed')
                LIMIT 1
                """,
                (bid, int(student["user_id"])),
            ).fetchone()
            if dup:
                db.execute("ROLLBACK")
                return {
                    "ok": False,
                    "status": 400,
                    "message": f"You already have an active request (#{dup['borrowing_id']} — {dup['status']}) for this textbook.",
                }
            today = datetime.now().strftime("%Y-%m-%d")
            cur = db.execute(
                """
                INSERT INTO Borrowings (
                    user_id, book_id, request_date, requested_duration_days, status, notes
                ) VALUES (?, ?, ?, ?, 'Pending', ?)
                """,
                (int(student["user_id"]), bid, today, duration_days, notes),
            )
            db.execute("COMMIT")
            return {
                "ok": True,
                "borrowing_id": cur.lastrowid,
                "requested_duration_days": duration_days,
                "message": (
                    f"Borrow request #{cur.lastrowid} submitted for '{book['title']}' "
                    f"({duration_days} days requested). Please wait for librarian approval before collecting at the library."
                ),
            }

        if action == "request_extension":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            brid_raw = str(payload.get("borrowing_id") or "").strip()
            if not brid_raw.isdigit():
                return {"ok": False, "status": 400, "message": "Invalid borrowing record."}
            brid = int(brid_raw)
            days_raw = str(payload.get("additional_days") or "").strip()
            if not days_raw.isdigit() or not (1 <= int(days_raw) <= Config.MAX_EXTENSION_DAYS):
                return {
                    "ok": False,
                    "status": 400,
                    "message": f"Additional days must be between 1 and {Config.MAX_EXTENSION_DAYS}.",
                }
            additional_days = int(days_raw)
            reason = (payload.get("reason") or "").strip()[:500]
            if len(reason) < 5:
                return {"ok": False, "status": 400, "message": "Please provide a brief reason for your extension request."}
            db.execute("BEGIN IMMEDIATE")
            br = db.execute(
                """
                SELECT br.*, b.title
                FROM Borrowings br JOIN Books b ON b.book_id = br.book_id
                WHERE br.borrowing_id = ? AND br.user_id = ?
                """,
                (brid, int(student["user_id"])),
            ).fetchone()
            if not br:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Borrowing record not found."}
            if br["status"] not in ("Issued", "Borrowed"):
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "Extensions can only be requested for currently issued books."}
            dup = db.execute(
                "SELECT 1 FROM Extension_Requests WHERE borrowing_id = ? AND status = 'Pending' LIMIT 1",
                (brid,),
            ).fetchone()
            if dup:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "You already have a pending extension request for this book."}
            base_due = br["due_date"] or datetime.now().strftime("%Y-%m-%d")
            try:
                base_dt = datetime.strptime(base_due[:10], "%Y-%m-%d").date()
            except ValueError:
                base_dt = datetime.now().date()
            requested_new_due = (base_dt + timedelta(days=additional_days)).strftime("%Y-%m-%d")
            try:
                cur = db.execute(
                    """
                    INSERT INTO Extension_Requests (
                        borrowing_id, user_id, original_due_date, requested_days,
                        requested_due_date, reason, status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'Pending')
                    """,
                    (brid, int(student["user_id"]), base_dt.strftime("%Y-%m-%d"), additional_days, requested_new_due, reason),
                )
                db.execute("COMMIT")
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "A pending extension request already exists for this book."}
            return {
                "ok": True,
                "extension_id": cur.lastrowid,
                "requested_due_date": requested_new_due,
                "message": f"Extension request submitted for '{br['title']}' (+{additional_days} days; requested return {requested_new_due}).",
            }

        if action == "report_lost_book":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            brid_raw = str(payload.get("borrowing_id") or "").strip()
            if not brid_raw.isdigit():
                return {"ok": False, "status": 400, "message": "Invalid borrowing record."}
            brid = int(brid_raw)
            description = (payload.get("description") or payload.get("explanation") or "").strip()[:1200]
            if len(description) < 8:
                return {
                    "ok": False,
                    "status": 400,
                    "message": "Please describe how the book was lost (at least 8 characters).",
                }
            br = db.execute(
                "SELECT br.*, b.title FROM Borrowings br JOIN Books b ON b.book_id = br.book_id WHERE br.borrowing_id = ? AND br.user_id = ?",
                (brid, int(student["user_id"])),
            ).fetchone()
            if not br:
                return {"ok": False, "status": 404, "message": "Borrowing record not found."}
            if br["status"] not in ("Issued", "Borrowed"):
                return {"ok": False, "status": 400, "message": "Only currently issued books can be reported lost."}
            cur = db.execute(
                """
                INSERT INTO Lost_Book_Reports (borrowing_id, user_id, book_id, description, status)
                VALUES (?, ?, ?, ?, 'Submitted')
                """,
                (brid, int(student["user_id"]), br["book_id"], description),
            )
            create_notification(
                db,
                user_id=int(student["user_id"]),
                notif_type="lost_report_submitted",
                title=f"Lost Book Report Received: {br['title']}",
                message="Your lost book report has been submitted to the librarian for review.",
                borrowing_id=brid,
                due_date_snapshot=f"lost-{cur.lastrowid}",
            )
            return {
                "ok": True,
                "report_id": cur.lastrowid,
                "message": f"Lost book report submitted for '{br['title']}'. The librarian will review it and reply in your dashboard.",
            }

        if action == "mark_notification_read":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            nid = int(payload["notification_id"])
            db.execute(
                "UPDATE Notifications SET is_read = 1 WHERE notification_id = ? AND user_id = ?",
                (nid, int(student["user_id"])),
            )
            return {"ok": True, "message": "Notification marked as read."}

        if action == "exchange_list":
            q = (payload.get("q") or "").strip()
            cat = (payload.get("category") or "").strip()
            cond = (payload.get("condition") or "").strip()
            clauses = ["el.status = 'Available'"]
            params = []
            if q:
                like = f"%{q}%"
                clauses.append("(el.title LIKE ? OR el.author LIKE ? OR el.category LIKE ?)")
                params.extend([like, like, like])
            if cat and cat.lower() != "all":
                clauses.append("LOWER(el.category) = LOWER(?)")
                params.append(cat)
            if cond in Config.BOOK_CONDITIONS:
                clauses.append("el.condition = ?")
                params.append(cond)
            rows = db.execute(
                f"""
                SELECT el.*, u.full_name AS owner_name
                FROM Exchange_Listings el
                JOIN Users u ON u.user_id = el.user_id
                WHERE {' AND '.join(clauses)}
                ORDER BY el.listing_id DESC
                """,
                params,
            ).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                pal = cover_palette(d["title"])
                d["cover_url"] = cover_url_for(d.get("image", ""))
                d["palette_bg"] = pal["bg"]
                d["palette_ink"] = pal["ink"]
                items.append(d)
            return {"listings": items, "categories": Config.CATEGORIES, "conditions": list(Config.BOOK_CONDITIONS)}

        if action == "exchange_create":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid = int(student["user_id"])
            title = (payload.get("title") or "").strip()
            author = (payload.get("author") or "").strip()
            category = (payload.get("category") or "").strip()
            description = (payload.get("description") or "").strip()
            condition = (payload.get("condition") or "Good").strip()
            preferred = (payload.get("preferred_exchange") or "").strip()[:200]
            if not title or not author or not category or not description:
                return {"ok": False, "status": 400, "message": "Title, author, CSE category, and description are required."}
            if category not in Config.CATEGORIES:
                return {"ok": False, "status": 400, "message": "Please choose a valid CSE category."}
            if condition not in Config.BOOK_CONDITIONS:
                condition = "Good"
            image = ""
            if payload.get("image_name") and payload.get("image_b64"):
                try:
                    image = save_upload_b64(payload["image_name"], payload["image_b64"])
                except ValueError as err_img:
                    return {"ok": False, "status": 400, "message": str(err_img)}
            cur = db.execute(
                """
                INSERT INTO Exchange_Listings (
                    user_id, title, author, category, description,
                    condition, preferred_exchange, image, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available')
                """,
                (uid, title[:180], author[:140], category[:80], description[:1500], condition, preferred, image),
            )
            return {"ok": True, "listing_id": cur.lastrowid, "message": f"Listed '{title}' on the CSE Book Exchange."}

        if action == "exchange_details":
            lid = int(payload["listing_id"])
            row = db.execute(
                """
                SELECT el.*, u.full_name AS owner_name, u.email AS owner_email
                FROM Exchange_Listings el JOIN Users u ON u.user_id = el.user_id
                WHERE el.listing_id = ?
                """,
                (lid,),
            ).fetchone()
            if not row or row["status"] == "Removed":
                return {"error": "not_found", "status": 404}
            listing = dict(row)
            pal = cover_palette(listing["title"])
            listing["cover_url"] = cover_url_for(listing.get("image", ""))
            listing["palette_bg"] = pal["bg"]
            listing["palette_ink"] = pal["ink"]
            my_listings = []
            existing_request = None
            uid = payload.get("user_id")
            if uid:
                my_listings = rows_to_list(db.execute(
                    "SELECT listing_id, title, author, condition FROM Exchange_Listings WHERE user_id = ? AND status = 'Available' AND listing_id != ? ORDER BY listing_id DESC",
                    (int(uid), lid),
                ).fetchall())
                existing_request = row_to_dict(db.execute(
                    "SELECT * FROM Exchange_Requests WHERE listing_id = ? AND requester_id = ? AND status IN ('Pending', 'Accepted') LIMIT 1",
                    (lid, int(uid)),
                ).fetchone())
            return {"listing": listing, "my_listings": my_listings, "existing_request": existing_request}

        if action == "exchange_request":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid = int(student["user_id"])
            lid = int(payload["listing_id"])
            listing = db.execute(
                "SELECT el.*, u.full_name AS owner_name FROM Exchange_Listings el JOIN Users u ON u.user_id = el.user_id WHERE el.listing_id = ?",
                (lid,),
            ).fetchone()
            if not listing or listing["status"] == "Removed":
                return {"ok": False, "status": 404, "message": "Listing not found."}
            if int(listing["user_id"]) == uid:
                return {"ok": False, "status": 400, "message": "You cannot request an exchange for your own book listing."}
            if listing["status"] != "Available":
                return {"ok": False, "status": 400, "message": "This textbook is no longer available for exchange."}
            offered_raw = str(payload.get("offered_book_id") or "").strip()
            offered_id = int(offered_raw) if offered_raw.isdigit() else None
            message = (payload.get("message") or "").strip()[:600]
            if offered_id is not None:
                owned = db.execute(
                    "SELECT 1 FROM Exchange_Listings WHERE listing_id = ? AND user_id = ? AND status = 'Available'",
                    (offered_id, uid),
                ).fetchone()
                if not owned:
                    return {"ok": False, "status": 400, "message": "Please choose one of your own available books to offer."}
            dup = db.execute(
                "SELECT 1 FROM Exchange_Requests WHERE listing_id = ? AND requester_id = ? AND status IN ('Pending', 'Accepted') LIMIT 1",
                (lid, uid),
            ).fetchone()
            if dup:
                return {"ok": False, "status": 400, "message": "You already have an active exchange request for this listing."}
            cur = db.execute(
                "INSERT INTO Exchange_Requests (listing_id, requester_id, offered_book_id, message, request_date, status) VALUES (?, ?, ?, ?, ?, 'Pending')",
                (lid, uid, offered_id, message, datetime.now().strftime("%Y-%m-%d")),
            )
            return {"ok": True, "request_id": cur.lastrowid, "message": f"Exchange request sent to {listing['owner_name']}. Track it in My Exchange."}

        if action == "exchange_report":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            lid = int(payload["listing_id"])
            reason = (payload.get("reason") or "Reported for review by student.").strip()[:300]
            row = db.execute("SELECT title FROM Exchange_Listings WHERE listing_id = ?", (lid,)).fetchone()
            if not row:
                return {"ok": False, "status": 404, "message": "Listing not found."}
            db.execute("UPDATE Exchange_Listings SET is_reported = 1, report_reason = ? WHERE listing_id = ?", (reason, lid))
            return {"ok": True, "message": "Thank you. This listing has been flagged for librarian review."}

        if action == "exchange_respond":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid = int(student["user_id"])
            rid = int(payload["request_id"])
            act = (payload.get("action") or "").strip().lower()
            if act not in ("accept", "reject"):
                return {"ok": False, "status": 400, "message": "Invalid action."}
            db.execute("BEGIN IMMEDIATE")
            req = db.execute(
                "SELECT er.*, el.user_id AS owner_id, el.title FROM Exchange_Requests er JOIN Exchange_Listings el ON el.listing_id = er.listing_id WHERE er.request_id = ?",
                (rid,),
            ).fetchone()
            if not req:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Request not found."}
            if int(req["owner_id"]) != uid:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 403, "message": "Only the book owner can accept or reject this request."}
            if req["status"] != "Pending":
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": f"This request is already {req['status']}."}
            if act == "accept":
                db.execute("UPDATE Exchange_Requests SET status = 'Accepted' WHERE request_id = ?", (rid,))
                db.execute("UPDATE Exchange_Listings SET status = 'Pending' WHERE listing_id = ?", (req["listing_id"],))
                db.execute("UPDATE Exchange_Requests SET status = 'Rejected' WHERE listing_id = ? AND request_id != ? AND status = 'Pending'", (req["listing_id"], rid))
                msg = f"Accepted exchange request for '{req['title']}'. Confirm completion after the physical swap."
            else:
                db.execute("UPDATE Exchange_Requests SET status = 'Rejected' WHERE request_id = ?", (rid,))
                msg = f"Rejected exchange request #{rid}."
            db.execute("COMMIT")
            return {"ok": True, "message": msg}

        if action == "exchange_confirm":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid_i = int(student["user_id"])
            rid = int(payload["request_id"])
            db.execute("BEGIN IMMEDIATE")
            req = db.execute(
                "SELECT er.*, el.user_id AS owner_id, el.title FROM Exchange_Requests er JOIN Exchange_Listings el ON el.listing_id = er.listing_id WHERE er.request_id = ?",
                (rid,),
            ).fetchone()
            if not req:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Request not found."}
            if uid_i not in (int(req["owner_id"]), int(req["requester_id"])):
                db.execute("ROLLBACK")
                return {"ok": False, "status": 403, "message": "You are not part of this exchange."}
            if req["status"] != "Accepted":
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "Only accepted exchanges can be confirmed complete."}
            owner_ok = int(req["owner_confirmed"] or 0) or (1 if uid_i == int(req["owner_id"]) else 0)
            req_ok = int(req["requester_confirmed"] or 0) or (1 if uid_i == int(req["requester_id"]) else 0)
            if owner_ok and req_ok:
                db.execute("UPDATE Exchange_Requests SET owner_confirmed = 1, requester_confirmed = 1, status = 'Completed' WHERE request_id = ?", (rid,))
                db.execute("UPDATE Exchange_Listings SET status = 'Exchanged' WHERE listing_id = ?", (req["listing_id"],))
                if req["offered_book_id"]:
                    db.execute("UPDATE Exchange_Listings SET status = 'Exchanged' WHERE listing_id = ?", (req["offered_book_id"],))
                msg = f"Exchange for '{req['title']}' is now marked Completed by both students!"
                completed = True
            else:
                db.execute("UPDATE Exchange_Requests SET owner_confirmed = ?, requester_confirmed = ? WHERE request_id = ?", (owner_ok, req_ok, rid))
                msg = "Your confirmation is saved. Waiting for the other student to confirm completion."
                completed = False
            db.execute("COMMIT")
            return {"ok": True, "completed": completed, "message": msg}

        if action == "register":
            full_name = (payload.get("full_name") or "").strip()
            email = (payload.get("email") or "").strip().lower()
            phone = (payload.get("phone") or "").strip()
            password = payload.get("password") or ""
            confirm = payload.get("confirm_password") or ""
            if len(full_name) < 2:
                return {"ok": False, "status": 400, "message": "Please enter your full name."}
            if not EMAIL_RE.match(email):
                return {"ok": False, "status": 400, "message": "Please enter a valid college email address."}
            if not is_allowed_student_email(email):
                return {
                    "ok": False,
                    "status": 403,
                    "access_restricted": True,
                    "title": Config.ACCESS_RESTRICTED_TITLE,
                    "message": Config.ACCESS_RESTRICTED_MESSAGE,
                }
            if phone and not PHONE_RE.match(phone):
                return {"ok": False, "status": 400, "message": "Please enter a valid phone number (7–20 digits)."}
            if len(password) < 8 or password != confirm:
                return {"ok": False, "status": 400, "message": "Passwords must match and be at least 8 characters long."}
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT user_id, password_hash, role FROM Users WHERE LOWER(TRIM(email)) = LOWER(?)", (email,)).fetchone()
            if existing:
                if existing["password_hash"] == "!CLAIM_REQUIRED" and existing["role"] == "user":
                    db.execute(
                        """
                        UPDATE Users
                        SET full_name=?, phone=?, password_hash=?
                        WHERE user_id=?
                        """,
                        (full_name[:120], phone[:20], hash_password(password), existing["user_id"]),
                    )
                    user_id = existing["user_id"]
                else:
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "A student account with that email address already exists."}
            else:
                cur = db.execute(
                    """
                    INSERT INTO Users (full_name, email, phone, password_hash, role)
                    VALUES (?, ?, ?, ?, 'user')
                    """,
                    (full_name[:120], email[:160], phone[:20], hash_password(password)),
                )
                user_id = cur.lastrowid
            db.execute("COMMIT")
            safe_user = row_to_dict(
                db.execute(
                    "SELECT user_id, full_name, email, username, phone, role FROM Users WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
            )
            return {
                "ok": True,
                "user": safe_user,
                "email": email,
                "message": "Account created successfully! You can now sign in with your @cambridge.edu.in email.",
            }

        if action == "login":
            email = (payload.get("email") or "").strip().lower()
            password = payload.get("password") or ""
            if email and not is_allowed_student_email(email):
                return {
                    "ok": False,
                    "status": 403,
                    "access_restricted": True,
                    "title": Config.ACCESS_RESTRICTED_TITLE,
                    "message": Config.ACCESS_RESTRICTED_MESSAGE,
                }
            user = db.execute(
                "SELECT * FROM Users WHERE LOWER(TRIM(email)) = LOWER(?) AND role = 'user'",
                (email,),
            ).fetchone()
            if user and user["password_hash"] == "!CLAIM_REQUIRED":
                return {
                    "ok": False,
                    "status": 401,
                    "message": "Please complete student registration with this email address to set your password before signing in.",
                }
            if not user or not verify_password(user["password_hash"], password):
                return {"ok": False, "status": 401, "message": "Invalid student email or password."}
            safe_user = {
                "user_id": user["user_id"],
                "full_name": user["full_name"],
                "email": user["email"],
                "username": user["username"],
                "phone": user["phone"],
                "role": user["role"],
            }
            return {"ok": True, "user": safe_user, "message": f"Welcome back, {user['full_name']}!"}

        if action == "librarian_login":
            identifier = (payload.get("identifier") or "").strip().lower()
            password = payload.get("password") or ""
            user = db.execute(
                "SELECT * FROM Users WHERE role = 'admin' AND (LOWER(email) = ? OR LOWER(COALESCE(username, '')) = ?)",
                (identifier, identifier),
            ).fetchone()
            if not user or not verify_password(user["password_hash"], password):
                return {"ok": False, "status": 401, "message": "Invalid librarian credentials."}
            safe_user = {
                "user_id": user["user_id"],
                "full_name": user["full_name"],
                "email": user["email"],
                "username": user["username"],
                "phone": user["phone"],
                "role": user["role"],
            }
            return {"ok": True, "user": safe_user, "message": f"Welcome to the Librarian Console, {user['full_name']}."}

        if action == "dashboard":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid = int(student["user_id"])
            sync_due_date_notifications(db)
            today_iso = datetime.now().strftime("%Y-%m-%d")
            raw_borrowings = rows_to_list(db.execute(
                """
                SELECT br.*, b.title, b.author, b.category, b.cover_image
                FROM Borrowings br JOIN Books b ON b.book_id = br.book_id
                WHERE br.user_id = ?
                ORDER BY br.borrowing_id DESC
                """,
                (uid,),
            ).fetchall())
            ext_rows = rows_to_list(db.execute(
                """
                SELECT er.*, b.title AS book_title
                FROM Extension_Requests er
                JOIN Borrowings br ON br.borrowing_id = er.borrowing_id
                JOIN Books b ON b.book_id = br.book_id
                WHERE er.user_id = ?
                ORDER BY er.extension_id DESC
                """,
                (uid,),
            ).fetchall())
            latest_ext_by_br = {}
            pending_ext_ids = set()
            for e in ext_rows:
                if e["borrowing_id"] not in latest_ext_by_br:
                    latest_ext_by_br[e["borrowing_id"]] = e
                if e["status"] == "Pending":
                    pending_ext_ids.add(e["borrowing_id"])
            borrowings = []
            for b in raw_borrowings:
                is_overdue, days_overdue = (
                    _compute_overdue_flag(b.get("due_date") or "", today_iso)
                    if b["status"] in ("Issued", "Borrowed")
                    else (False, 0)
                )
                b["is_overdue"] = is_overdue
                b["days_overdue"] = days_overdue
                b["has_pending_extension"] = b["borrowing_id"] in pending_ext_ids
                b["latest_extension"] = latest_ext_by_br.get(b["borrowing_id"])
                borrowings.append(b)
            notifications = rows_to_list(db.execute(
                """
                SELECT * FROM Notifications
                WHERE user_id = ?
                ORDER BY is_read ASC, notification_id DESC
                LIMIT 30
                """,
                (uid,),
            ).fetchall())
            unread_notifications = sum(1 for n in notifications if not int(n.get("is_read") or 0))
            lost_reports = rows_to_list(db.execute(
                """
                SELECT lr.*, b.title AS book_title, b.author AS book_author
                FROM Lost_Book_Reports lr
                JOIN Books b ON b.book_id = lr.book_id
                WHERE lr.user_id = ?
                ORDER BY lr.report_id DESC
                """,
                (uid,),
            ).fetchall())
            listings = rows_to_list(db.execute("SELECT * FROM Exchange_Listings WHERE user_id = ? ORDER BY listing_id DESC", (uid,)).fetchall())
            incoming = rows_to_list(db.execute(
                """
                SELECT er.*, el.title AS listing_title, el.status AS listing_status,
                       u.full_name AS requester_name, u.email AS requester_email, off.title AS offered_title
                FROM Exchange_Requests er
                JOIN Exchange_Listings el ON el.listing_id = er.listing_id
                JOIN Users u ON u.user_id = er.requester_id
                LEFT JOIN Exchange_Listings off ON off.listing_id = er.offered_book_id
                WHERE el.user_id = ? ORDER BY er.request_id DESC
                """,
                (uid,),
            ).fetchall())
            outgoing = rows_to_list(db.execute(
                """
                SELECT er.*, el.title AS listing_title, el.status AS listing_status,
                       u.full_name AS owner_name, off.title AS offered_title
                FROM Exchange_Requests er
                JOIN Exchange_Listings el ON el.listing_id = er.listing_id
                JOIN Users u ON u.user_id = el.user_id
                LEFT JOIN Exchange_Listings off ON off.listing_id = er.offered_book_id
                WHERE er.requester_id = ? ORDER BY er.request_id DESC
                """,
                (uid,),
            ).fetchall())
            return {
                "borrowings": borrowings,
                "pending_borrowings": [b for b in borrowings if b["status"] in ("Pending", "Approved")],
                "issued_borrowings": [b for b in borrowings if b["status"] in ("Issued", "Borrowed")],
                "active_borrowings": [b for b in borrowings if b["status"] in ("Pending", "Approved", "Issued", "Borrowed")],
                "reading_history": [b for b in borrowings if b["status"] == "Returned"],
                "extension_requests": ext_rows,
                "notifications": notifications,
                "unread_notifications": unread_notifications,
                "lost_reports": lost_reports,
                "listings": listings,
                "incoming": incoming,
                "outgoing": outgoing,
                "today_iso": today_iso,
                "extension_day_options": list(Config.EXTENSION_DAY_OPTIONS),
                "max_extension_days": Config.MAX_EXTENSION_DAYS,
                "collection": _collection_info(),
            }

        if action == "update_profile":
            student, err = _assert_active_student(db, payload.get("user_id"))
            if err:
                return err
            uid = int(student["user_id"])
            full_name = (payload.get("full_name") or "").strip()
            phone = (payload.get("phone") or "").strip()
            if len(full_name) < 2:
                return {"ok": False, "status": 400, "message": "Full name must be at least 2 characters."}
            if phone and not PHONE_RE.match(phone):
                return {"ok": False, "status": 400, "message": "Enter a valid phone number."}
            db.execute("UPDATE Users SET full_name = ?, phone = ? WHERE user_id = ?", (full_name[:120], phone[:20], uid))
            return {"ok": True, "message": "Profile settings updated."}

        if action == "about":
            return {
                "stats": {
                    "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                    "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
                    "successful_exchanges": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Completed'").fetchone()[0],
                    "categories": len(Config.CATEGORIES),
                }
            }

        if action == "contact":
            name = (payload.get("name") or "").strip()
            email = (payload.get("email") or "").strip().lower()
            subject = (payload.get("subject") or "").strip()
            message = (payload.get("message") or "").strip()
            if len(name) < 2 or not EMAIL_RE.match(email) or not subject or len(message) < 5:
                return {"ok": False, "status": 400, "message": "Please complete all fields with a valid email and message."}
            cur = db.execute("INSERT INTO Contact_Messages (name, email, subject, message) VALUES (?, ?, ?, ?)", (name[:120], email[:160], subject[:160], message[:2000]))
            return {"ok": True, "message_id": cur.lastrowid, "message": "Thank you for reaching out! Your message has been saved."}

        if action == "admin_setup":
            if admin_exists(db):
                return {
                    "ok": False,
                    "status": 403,
                    "locked": True,
                    "message": Config.SINGLE_LIBRARIAN_MESSAGE,
                }
            full_name = (payload.get("full_name") or "").strip()
            email = (payload.get("email") or "").strip().lower()
            username = (payload.get("username") or "").strip().lower()
            phone = (payload.get("phone") or "").strip()
            password = payload.get("password") or ""
            confirm = payload.get("confirm_password") or ""
            if len(full_name) < 2 or not EMAIL_RE.match(email) or len(password) < 8 or password != confirm:
                return {"ok": False, "status": 400, "message": "Enter a valid name, email, and matching passwords (at least 8 characters)."}
            if username and not USERNAME_RE.match(username):
                return {"ok": False, "status": 400, "message": "Username must be 3–40 characters (letters, numbers, dots, underscores, hyphens)."}
            db.execute("BEGIN IMMEDIATE")
            if admin_exists(db):
                db.execute("ROLLBACK")
                return {
                    "ok": False,
                    "status": 403,
                    "locked": True,
                    "message": Config.SINGLE_LIBRARIAN_MESSAGE,
                }
            try:
                cur = db.execute(
                    """
                    INSERT INTO Users (full_name, email, username, phone, password_hash, role)
                    VALUES (?, ?, ?, ?, ?, 'admin')
                    """,
                    (full_name[:120], email[:160], username or None, phone[:20], hash_password(password)),
                )
                db.execute("COMMIT")
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                if admin_exists(db):
                    return {"ok": False, "status": 403, "locked": True, "message": Config.SINGLE_LIBRARIAN_MESSAGE}
                return {"ok": False, "status": 400, "message": "That email or username is already in use."}
            user = row_to_dict(db.execute("SELECT user_id, full_name, email, username, phone, role FROM Users WHERE user_id = ?", (cur.lastrowid,)).fetchone())
            return {"ok": True, "user": user, "message": "Single librarian account created successfully."}

        if action == "admin_data":
            sync_due_date_notifications(db)
            today_iso = datetime.now().strftime("%Y-%m-%d")
            section = (payload.get("section") or "overview").strip()
            q = (payload.get("q") or "").strip()
            edit_id = payload.get("edit_book")
            edit_book = row_to_dict(db.execute("SELECT * FROM Books WHERE book_id = ?", (int(edit_id),)).fetchone()) if edit_id and str(edit_id).isdigit() else None
            pending_ext_count = db.execute("SELECT COUNT(*) FROM Extension_Requests WHERE status = 'Pending'").fetchone()[0]
            open_lost_count = db.execute("SELECT COUNT(*) FROM Lost_Book_Reports WHERE status IN ('Submitted', 'Under Review', 'Action Required')").fetchone()[0]
            overdue_count = db.execute(
                "SELECT COUNT(*) FROM Borrowings WHERE status IN ('Issued', 'Borrowed') AND due_date IS NOT NULL AND due_date != '' AND due_date < ?",
                (today_iso,),
            ).fetchone()[0]
            stats = {
                "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                "available_books": db.execute("SELECT COUNT(*) FROM Books WHERE availability_status IN ('Available', 'Partially Available')").fetchone()[0],
                "borrowed_books": db.execute("SELECT COALESCE(SUM(borrowed_copies), 0) FROM Books").fetchone()[0],
                "reserved_books": db.execute("SELECT COALESCE(SUM(reserved_copies), 0) FROM Books").fetchone()[0],
                "pending_borrow_requests": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Pending'").fetchone()[0],
                "pending_extensions": pending_ext_count,
                "open_lost_reports": open_lost_count,
                "overdue_books": overdue_count,
                "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
                "active_exchange_listings": db.execute("SELECT COUNT(*) FROM Exchange_Listings WHERE status = 'Available'").fetchone()[0],
                "pending_exchange_requests": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Pending'").fetchone()[0],
                "total_copies": db.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
                "available_copies": db.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0],
            }
            books = rows_to_list(db.execute("SELECT * FROM Books ORDER BY book_id ASC").fetchall())
            if q and section in ("issued", "returns"):
                like = f"%{q}%"
                raw_issued = rows_to_list(db.execute(
                    """
                    SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
                    FROM Borrowings br JOIN Books b ON b.book_id = br.book_id JOIN Users u ON u.user_id = br.user_id
                    WHERE br.status IN ('Issued', 'Borrowed') AND (u.full_name LIKE ? OR b.title LIKE ?)
                    ORDER BY br.due_date ASC, br.borrowing_id DESC
                    """,
                    (like, like),
                ).fetchall())
            else:
                raw_issued = rows_to_list(db.execute(
                    """
                    SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
                    FROM Borrowings br JOIN Books b ON b.book_id = br.book_id JOIN Users u ON u.user_id = br.user_id
                    WHERE br.status IN ('Issued', 'Borrowed')
                    ORDER BY br.due_date ASC, br.borrowing_id DESC
                    """
                ).fetchall())
            issued_books = []
            for row in raw_issued:
                is_ov, days_ov = _compute_overdue_flag(row.get("due_date") or "", today_iso)
                row["is_overdue"] = is_ov
                row["days_overdue"] = days_ov
                issued_books.append(row)
            overdue_books = [r for r in issued_books if r["is_overdue"]]
            borrowings = rows_to_list(db.execute(
                """
                SELECT br.*, b.title, b.author, b.available_copies, b.total_copies,
                       u.full_name AS student_name, u.email AS student_email
                FROM Borrowings br JOIN Books b ON b.book_id = br.book_id JOIN Users u ON u.user_id = br.user_id
                ORDER BY CASE br.status
                    WHEN 'Pending' THEN 0 WHEN 'Approved' THEN 1 WHEN 'Issued' THEN 2 WHEN 'Borrowed' THEN 2 WHEN 'Returned' THEN 3 ELSE 4
                END, br.borrowing_id DESC
                """
            ).fetchall())
            extension_requests = rows_to_list(db.execute(
                """
                SELECT er.*, br.status AS borrowing_status, br.due_date AS current_borrowing_due,
                       b.title AS book_title, u.full_name AS student_name, u.email AS student_email
                FROM Extension_Requests er
                JOIN Borrowings br ON br.borrowing_id = er.borrowing_id
                JOIN Books b ON b.book_id = br.book_id
                JOIN Users u ON u.user_id = er.user_id
                ORDER BY CASE er.status WHEN 'Pending' THEN 0 ELSE 1 END, er.extension_id DESC
                """
            ).fetchall())
            lost_reports = rows_to_list(db.execute(
                """
                SELECT lr.*, b.title AS book_title, b.author AS book_author,
                       br.due_date AS due_date, br.status AS borrowing_status,
                       u.full_name AS student_name, u.email AS student_email
                FROM Lost_Book_Reports lr
                JOIN Books b ON b.book_id = lr.book_id
                JOIN Borrowings br ON br.borrowing_id = lr.borrowing_id
                JOIN Users u ON u.user_id = lr.user_id
                ORDER BY CASE lr.status
                    WHEN 'Submitted' THEN 0 WHEN 'Under Review' THEN 1 WHEN 'Action Required' THEN 2 ELSE 3
                END, lr.report_id DESC
                """
            ).fetchall())
            email_logs = rows_to_list(db.execute("SELECT * FROM Email_Log ORDER BY email_id DESC LIMIT 40").fetchall())
            exchange_listings = rows_to_list(db.execute(
                "SELECT el.*, u.full_name AS owner_name, u.email AS owner_email FROM Exchange_Listings el JOIN Users u ON u.user_id = el.user_id ORDER BY el.is_reported DESC, el.listing_id DESC"
            ).fetchall())
            exchange_requests = rows_to_list(db.execute(
                """
                SELECT er.*, el.title AS listing_title, owner.full_name AS owner_name,
                       req_u.full_name AS requester_name, off.title AS offered_title
                FROM Exchange_Requests er
                JOIN Exchange_Listings el ON el.listing_id = er.listing_id
                JOIN Users owner ON owner.user_id = el.user_id
                JOIN Users req_u ON req_u.user_id = er.requester_id
                LEFT JOIN Exchange_Listings off ON off.listing_id = er.offered_book_id
                ORDER BY er.request_id DESC
                """
            ).fetchall())
            students = rows_to_list(db.execute(
                """
                SELECT u.user_id, u.full_name, u.email, u.phone, u.role, u.created_at,
                       (SELECT COUNT(*) FROM Borrowings br WHERE br.user_id = u.user_id) AS borrow_count,
                       (SELECT COUNT(*) FROM Borrowings br WHERE br.user_id = u.user_id AND br.status IN ('Issued', 'Borrowed')) AS active_loans,
                       (SELECT COUNT(*) FROM Exchange_Listings el WHERE el.user_id = u.user_id) AS listing_count
                FROM Users u WHERE u.role = 'user' ORDER BY u.user_id DESC
                """
            ).fetchall())
            messages = rows_to_list(db.execute("SELECT * FROM Contact_Messages ORDER BY message_id DESC").fetchall())
            status_breakdown = {
                st: db.execute("SELECT COUNT(*) FROM Books WHERE availability_status = ?", (st,)).fetchone()[0]
                for st in Config.AVAILABILITY_STATUSES
            }
            borrow_status_breakdown = {
                "Pending": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Pending'").fetchone()[0],
                "Approved": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Approved'").fetchone()[0],
                "Issued": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status IN ('Issued', 'Borrowed')").fetchone()[0],
                "Returned": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Returned'").fetchone()[0],
                "Rejected": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Rejected'").fetchone()[0],
            }
            return {
                "stats": stats,
                "books": books,
                "edit_book": edit_book,
                "borrowings": borrowings,
                "issued_books": issued_books,
                "overdue_books": overdue_books,
                "extension_requests": extension_requests,
                "lost_reports": lost_reports,
                "email_logs": email_logs,
                "exchange_listings": exchange_listings,
                "exchange_requests": exchange_requests,
                "students": students,
                "messages": messages,
                "categories": Config.CATEGORIES,
                "allowed_durations": list(Config.ALLOWED_DURATIONS),
                "lost_report_statuses": list(Config.LOST_REPORT_STATUSES),
                "smtp_configured": is_smtp_configured(),
                "today_iso": today_iso,
                "category_counts": compute_category_counts(db),
                "status_breakdown": status_breakdown,
                "borrow_status_breakdown": borrow_status_breakdown,
            }

        if action == "admin_add_book":
            title = (payload.get("title") or "").strip()
            author = (payload.get("author") or "").strip()
            category = (payload.get("category") or "").strip()
            description = (payload.get("description") or "").strip()
            publisher = (payload.get("publisher") or "").strip()
            yr_raw = str(payload.get("publication_year") or "").strip()
            isbn = (payload.get("isbn") or "").strip() or None
            raw_c = payload.get("total_copies")
            copies_raw = (str(raw_c) if raw_c is not None else "1").strip()
            total_copies = max(0, int(copies_raw)) if copies_raw.isdigit() else 1
            is_featured = 1 if str(payload.get("is_featured")) == "1" else 0
            if not title or not author or not category or not description:
                return {"ok": False, "status": 400, "message": "Title, author, category, and description are required."}
            if category not in Config.CATEGORIES:
                return {"ok": False, "status": 400, "message": "Please choose a valid CSE category."}
            cover_image = ""
            if payload.get("cover_name") and payload.get("cover_b64"):
                try:
                    cover_image = save_upload_b64(payload["cover_name"], payload["cover_b64"])
                except ValueError as err_img:
                    return {"ok": False, "status": 400, "message": str(err_img)}
            status = compute_availability_status(total_copies, total_copies, 0, 0)
            cur = db.execute(
                """
                INSERT INTO Books (
                    title, author, category, description, publisher, publication_year, isbn,
                    cover_image, total_copies, available_copies, reserved_copies, borrowed_copies,
                    shelf_location, availability_status, is_featured
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)
                """,
                (title[:180], author[:140], category[:80], description[:1500], publisher[:120],
                 int(yr_raw) if yr_raw.isdigit() else None, isbn, cover_image, total_copies, total_copies,
                 f"CSE-{category[:3].upper()}", status, is_featured),
            )
            return {"ok": True, "book_id": cur.lastrowid, "message": f"Added '{title}' to the CSE library catalogue."}

        if action == "admin_edit_book":
            bid = int(payload["book_id"])
            existing = db.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not existing:
                return {"ok": False, "status": 404, "message": "Book not found."}
            title = (payload.get("title") or "").strip()
            author = (payload.get("author") or "").strip()
            category = (payload.get("category") or "").strip()
            description = (payload.get("description") or "").strip()
            publisher = (payload.get("publisher") or "").strip()
            yr_raw = str(payload.get("publication_year") or "").strip()
            isbn = (payload.get("isbn") or "").strip() or None
            raw_c = payload.get("total_copies")
            copies_raw = (str(raw_c) if raw_c is not None else str(existing["total_copies"])).strip()
            new_total = int(copies_raw) if copies_raw.isdigit() else int(existing["total_copies"])
            committed = int(existing["reserved_copies"]) + int(existing["borrowed_copies"])
            is_featured = 1 if str(payload.get("is_featured")) == "1" else 0
            if not title or not author or not category or not description:
                return {"ok": False, "status": 400, "message": "Title, author, category, and description are required."}
            if category not in Config.CATEGORIES:
                return {"ok": False, "status": 400, "message": "Please choose a valid CSE category."}
            if new_total < committed:
                return {"ok": False, "status": 400, "message": f"Total copies cannot be lower than {committed} (currently issued/reserved)."}
            cover_image = existing["cover_image"]
            if payload.get("cover_name") and payload.get("cover_b64"):
                try:
                    cover_image = save_upload_b64(payload["cover_name"], payload["cover_b64"])
                except ValueError as err_img:
                    return {"ok": False, "status": 400, "message": str(err_img)}
            new_avail = new_total - committed
            status = compute_availability_status(new_avail, new_total, int(existing["reserved_copies"]), int(existing["borrowed_copies"]))
            db.execute(
                """
                UPDATE Books SET title=?, author=?, category=?, description=?, publisher=?, publication_year=?,
                    isbn=?, cover_image=?, total_copies=?, available_copies=?, availability_status=?, is_featured=?
                WHERE book_id=?
                """,
                (title[:180], author[:140], category[:80], description[:1500], publisher[:120],
                 int(yr_raw) if yr_raw.isdigit() else None, isbn, cover_image, new_total, new_avail, status, is_featured, bid),
            )
            return {"ok": True, "message": f"Updated '{title}'."}

        if action == "admin_update_quantity":
            bid = int(payload["book_id"])
            raw_c = payload.get("total_copies")
            raw_total = (str(raw_c) if raw_c is not None else "").strip()
            if not raw_total.isdigit():
                return {"ok": False, "status": 400, "message": "Enter a valid non-negative integer for total copies."}
            new_total = int(raw_total)
            db.execute("BEGIN IMMEDIATE")
            book = db.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not book:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Book not found."}
            committed = int(book["reserved_copies"]) + int(book["borrowed_copies"])
            if new_total < committed:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": f"Cannot reduce '{book['title']}' below {committed} copies currently issued or reserved."}
            new_avail = new_total - committed
            new_status = compute_availability_status(new_avail, new_total, int(book["reserved_copies"]), int(book["borrowed_copies"]))
            db.execute("UPDATE Books SET total_copies=?, available_copies=?, availability_status=? WHERE book_id=?", (new_total, new_avail, new_status, bid))
            db.execute("COMMIT")
            return {"ok": True, "status": new_status, "available_copies": new_avail, "message": f"Updated '{book['title']}' to {new_avail}/{new_total} copies ({new_status})."}

        if action == "admin_delete_book":
            bid = int(payload["book_id"])
            book = db.execute("SELECT title, reserved_copies, borrowed_copies FROM Books WHERE book_id = ?", (bid,)).fetchone()
            if not book:
                return {"ok": False, "status": 404, "message": "Book not found."}
            if (int(book["reserved_copies"]) + int(book["borrowed_copies"])) > 0:
                return {"ok": False, "status": 400, "message": f"Cannot delete '{book['title']}' while copies are issued or reserved."}
            db.execute("DELETE FROM Books WHERE book_id = ?", (bid,))
            return {"ok": True, "message": f"Deleted '{book['title']}'."}

        if action == "admin_borrowing_status":
            brid = int(payload["borrowing_id"])
            act = (payload.get("action") or "").strip().lower()
            if act not in ("approve", "reject", "issue", "return"):
                return {"ok": False, "status": 400, "message": "Invalid action."}
            today = datetime.now()
            today_iso = today.strftime("%Y-%m-%d")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """
                SELECT br.*, b.title, b.total_copies, b.available_copies, b.reserved_copies, b.borrowed_copies,
                       u.full_name AS student_name, u.email AS student_email
                FROM Borrowings br
                JOIN Books b ON b.book_id = br.book_id
                JOIN Users u ON u.user_id = br.user_id
                WHERE br.borrowing_id = ?
                """,
                (brid,),
            ).fetchone()
            if not row:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Borrowing record not found."}
            bid = row["book_id"]
            avail, resv, brwd, total = int(row["available_copies"]), int(row["reserved_copies"]), int(row["borrowed_copies"]), int(row["total_copies"])
            st = row["status"]
            default_dur = int(row["approved_duration_days"] or row["requested_duration_days"] or Config.LOAN_DURATION_DAYS)
            approved_dur = parse_duration(payload.get("approved_duration_days"), default=default_dur) or default_dur
            due_iso = (today + timedelta(days=approved_dur)).strftime("%Y-%m-%d")
            mail_result = None
            if act == "approve":
                if st != "Pending":
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Only Pending requests can be approved."}
                if avail <= 0:
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": f"No copies of '{row['title']}' are currently available."}
                new_avail, new_resv = avail - 1, resv + 1
                bst = compute_availability_status(new_avail, total, new_resv, brwd)
                db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
                db.execute(
                    """
                    UPDATE Borrowings
                    SET status='Approved', approved_duration_days=?, approved_date=?, due_date=?,
                        admin_notes=?
                    WHERE borrowing_id=?
                    """,
                    (
                        approved_dur,
                        today_iso,
                        due_iso,
                        f"Approved for {approved_dur} days. Ready for physical collection.",
                        brid,
                    ),
                )
                create_notification(
                    db,
                    user_id=row["user_id"],
                    notif_type="borrow_approved",
                    title=f"Request Approved: {row['title']}",
                    message=(
                        f"Approved for {approved_dur} days (expected due date {due_iso}). "
                        f"Collect at {Config.COLLECTION_LOCATION} ({Config.COLLECTION_TIMINGS})."
                    ),
                    borrowing_id=brid,
                    due_date_snapshot=due_iso,
                )
                db.execute("COMMIT")
                mail_result = send_approval_email(
                    db,
                    student_email=row["student_email"],
                    student_name=row["student_name"],
                    book_title=row["title"],
                    approved_duration_days=approved_dur,
                    due_date=due_iso,
                    borrowing_id=brid,
                )
                email_note = " Approval email sent." if mail_result["sent"] else f" ({mail_result['message']})"
                return {
                    "ok": True,
                    "approved_duration_days": approved_dur,
                    "due_date": due_iso,
                    "email_status": mail_result["status"],
                    "message": f"Approved borrowing request #{brid} for {approved_dur} days (expected due {due_iso}).{email_note}",
                }
            elif act == "issue":
                if st not in ("Approved", "Pending"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Only Approved or Pending requests can be issued."}
                was_pending = st == "Pending"
                if was_pending:
                    if avail <= 0:
                        db.execute("ROLLBACK")
                        return {"ok": False, "status": 400, "message": "No physical copies available to issue."}
                    new_avail, new_resv, new_brwd = avail - 1, resv, brwd + 1
                else:
                    new_avail, new_resv, new_brwd = avail, max(0, resv - 1), brwd + 1
                bst = compute_availability_status(new_avail, total, new_resv, new_brwd)
                db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, new_brwd, bst, bid))
                db.execute(
                    """
                    UPDATE Borrowings
                    SET status='Issued', borrow_date=?, approved_date=COALESCE(approved_date, ?),
                        approved_duration_days=?, due_date=?, admin_notes=?
                    WHERE borrowing_id=?
                    """,
                    (today_iso, today_iso, approved_dur, due_iso, f"Issued ({approved_dur}-day loan).", brid),
                )
                db.execute("COMMIT")
                sync_due_date_notifications(db)
                if was_pending:
                    mail_result = send_approval_email(
                        db,
                        student_email=row["student_email"],
                        student_name=row["student_name"],
                        book_title=row["title"],
                        approved_duration_days=approved_dur,
                        due_date=due_iso,
                        borrowing_id=brid,
                    )
                    email_note = " Approval email sent." if mail_result["sent"] else f" ({mail_result['message']})"
                else:
                    email_note = ""
                return {
                    "ok": True,
                    "approved_duration_days": approved_dur,
                    "due_date": due_iso,
                    "email_status": mail_result["status"] if mail_result else None,
                    "message": f"Issued '{row['title']}' for {approved_dur} days (due {due_iso}).{email_note}",
                }
            elif act == "return":
                if st not in ("Issued", "Borrowed"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Only Issued books can be marked returned."}
                new_brwd = max(0, brwd - 1)
                new_avail = min(total - resv - new_brwd, avail + 1)
                bst = compute_availability_status(new_avail, total, resv, new_brwd)
                db.execute("UPDATE Books SET available_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_brwd, bst, bid))
                db.execute("UPDATE Borrowings SET status='Returned', return_date=?, admin_notes='Returned and verified.' WHERE borrowing_id=?", (today_iso, brid))
                clear_future_reminders_for_borrowing(db, brid, row["due_date"])
                db.execute("COMMIT")
                return {"ok": True, "message": f"Marked '{row['title']}' as Returned."}
            else:
                if st not in ("Pending", "Approved"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Cannot reject an issued or returned record."}
                if st == "Approved" and resv > 0:
                    new_resv, new_avail = resv - 1, min(total, avail + 1)
                    bst = compute_availability_status(new_avail, total, new_resv, brwd)
                    db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
                db.execute("UPDATE Borrowings SET status='Rejected', admin_notes='Rejected by librarian.' WHERE borrowing_id=?", (brid,))
                db.execute("COMMIT")
                return {"ok": True, "message": f"Rejected borrowing request #{brid}."}

        if action == "admin_review_extension":
            ext_id = int(payload["extension_id"])
            act = (payload.get("action") or "").strip().lower()
            librarian_notes = (payload.get("librarian_notes") or payload.get("librarian_note") or "").strip()[:400]
            if act not in ("approve", "reject"):
                return {"ok": False, "status": 400, "message": "Invalid extension action."}
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            db.execute("BEGIN IMMEDIATE")
            ext = db.execute(
                """
                SELECT er.*, br.due_date, br.approved_duration_days, br.requested_duration_days,
                       br.status AS br_status, b.title AS book_title
                FROM Extension_Requests er
                JOIN Borrowings br ON br.borrowing_id = er.borrowing_id
                JOIN Books b ON b.book_id = br.book_id
                WHERE er.extension_id = ?
                """,
                (ext_id,),
            ).fetchone()
            if not ext:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Extension request not found."}
            if ext["status"] != "Pending":
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": f"This extension request is already {ext['status']}."}
            if act == "approve":
                if ext["br_status"] not in ("Issued", "Borrowed"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Cannot approve extension for a book that is no longer issued."}
                old_due = (ext["due_date"] or ext["original_due_date"] or datetime.now().strftime("%Y-%m-%d"))[:10]
                try:
                    base_dt = datetime.strptime(old_due, "%Y-%m-%d").date()
                except ValueError:
                    base_dt = datetime.now().date()
                req_days = int(ext["requested_days"])
                new_due = (base_dt + timedelta(days=req_days)).strftime("%Y-%m-%d")
                prev_dur = int(ext["approved_duration_days"] or ext["requested_duration_days"] or Config.LOAN_DURATION_DAYS)
                new_dur = prev_dur + req_days
                db.execute(
                    "UPDATE Borrowings SET due_date = ?, approved_duration_days = ?, admin_notes = ? WHERE borrowing_id = ?",
                    (new_due, new_dur, f"Extension approved (+{req_days} days); new due date {new_due}.", ext["borrowing_id"]),
                )
                db.execute(
                    "UPDATE Extension_Requests SET status = 'Approved', librarian_notes = ?, reviewed_at = ? WHERE extension_id = ?",
                    (librarian_notes or "Approved by librarian.", now_str, ext_id),
                )
                clear_future_reminders_for_borrowing(db, ext["borrowing_id"], old_due)
                create_notification(
                    db,
                    user_id=ext["user_id"],
                    notif_type="extension_approved",
                    title=f"Extension Approved: {ext['book_title']}",
                    message=(
                        f"Your return extension (+{req_days} days) was approved. "
                        f"Your new due date is {new_due}."
                        + (f" Note: {librarian_notes}" if librarian_notes else "")
                    ),
                    borrowing_id=ext["borrowing_id"],
                    due_date_snapshot=new_due,
                )
                db.execute("COMMIT")
                sync_due_date_notifications(db)
                return {
                    "ok": True,
                    "new_due_date": new_due,
                    "approved_duration_days": new_dur,
                    "message": f"Approved extension for '{ext['book_title']}'. Updated due date to {new_due}.",
                }
            else:
                db.execute(
                    "UPDATE Extension_Requests SET status = 'Rejected', librarian_notes = ?, reviewed_at = ? WHERE extension_id = ?",
                    (librarian_notes or "Declined by librarian. Original return date applies.", now_str, ext_id),
                )
                create_notification(
                    db,
                    user_id=ext["user_id"],
                    notif_type="extension_rejected",
                    title=f"Extension Declined: {ext['book_title']}",
                    message=(
                        f"Your extension request was declined. Original due date {ext['due_date']} still applies."
                        + (f" Note: {librarian_notes}" if librarian_notes else "")
                    ),
                    borrowing_id=ext["borrowing_id"],
                    due_date_snapshot=f"ext-rej-{ext_id}",
                )
                db.execute("COMMIT")
                return {"ok": True, "message": f"Rejected extension request #{ext_id}. Original return date unchanged."}

        if action == "admin_respond_lost_report":
            report_id = int(payload["report_id"])
            new_status = (payload.get("status") or "Under Review").strip()
            librarian_response = (payload.get("librarian_response") or "").strip()[:1000]
            if new_status not in Config.LOST_REPORT_STATUSES:
                return {"ok": False, "status": 400, "message": "Invalid lost report status."}
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            report = db.execute(
                """
                SELECT lr.*, b.title AS book_title,
                       u.full_name AS student_name, u.email AS student_email
                FROM Lost_Book_Reports lr
                JOIN Books b ON b.book_id = lr.book_id
                JOIN Users u ON u.user_id = lr.user_id
                WHERE lr.report_id = ?
                """,
                (report_id,),
            ).fetchone()
            if not report:
                return {"ok": False, "status": 404, "message": "Lost book report not found."}
            db.execute(
                """
                UPDATE Lost_Book_Reports
                SET status = ?, librarian_response = ?, updated_at = ?
                WHERE report_id = ?
                """,
                (new_status, librarian_response, now_str, report_id),
            )
            create_notification(
                db,
                user_id=report["user_id"],
                notif_type="lost_report_update",
                title=f"Lost Book Update ({new_status}): {report['book_title']}",
                message=(
                    f"Status updated to {new_status}."
                    + (f" Librarian note: {librarian_response}" if librarian_response else "")
                ),
                borrowing_id=report["borrowing_id"],
                due_date_snapshot=f"lost-{report_id}-{new_status}-{now_str}",
            )
            mail_result = send_lost_report_response_email(
                db,
                student_email=report["student_email"],
                student_name=report["student_name"],
                book_title=report["book_title"],
                status=new_status,
                librarian_response=librarian_response,
                borrowing_id=report["borrowing_id"],
            )
            if mail_result["sent"]:
                msg = f"Updated lost book report #{report_id} to {new_status} and emailed the response to {report['student_email']}."
            else:
                msg = f"Updated lost book report #{report_id} to {new_status}. Email status: {mail_result['message']}"
            return {
                "ok": True,
                "email_status": mail_result["status"],
                "message": msg,
            }

        if action == "admin_manage_listing":
            lid = int(payload["listing_id"])
            act = (payload.get("action") or "").strip().lower()
            if act == "dismiss":
                db.execute("UPDATE Exchange_Listings SET is_reported = 0, report_reason = '' WHERE listing_id = ?", (lid,))
                return {"ok": True, "message": "Dismissed report flag."}
            if act == "remove":
                db.execute("UPDATE Exchange_Listings SET status = 'Removed', is_reported = 0 WHERE listing_id = ?", (lid,))
                return {"ok": True, "message": "Removed exchange listing from public view."}
            return {"ok": False, "status": 400, "message": "Invalid action."}

        return {"error": f"Unknown action: {action}", "status": 400}
    finally:
        db.close()


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "meta"
    raw = sys.stdin.read()
    payload = json.loads(raw) if raw.strip() else {}
    print(json.dumps(handle(action, payload), default=str))
