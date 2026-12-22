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

from backend.auth import hash_password, verify_password
from backend.config import Config
from backend.database import compute_availability_status, get_connection, init_database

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
    result = []
    for r in rows:
        d = dict(r)
        pal = cover_palette(d["title"])
        d["cover_url"] = cover_url_for(d.get("cover_image", ""))
        d["palette_bg"] = pal["bg"]
        d["palette_ink"] = pal["ink"]
        d["detail_url"] = f"/books/{d['book_id']}"
        d["borrow_url"] = f"/books/{d['book_id']}"
        result.append(d)
    return result


def admin_exists(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM Users WHERE role = 'admin' LIMIT 1").fetchone() is not None


def handle(action: str, payload: dict):
    db = get_connection()
    try:
        if action == "meta":
            return {
                "categories": Config.CATEGORIES,
                "conditions": list(Config.BOOK_CONDITIONS),
                "availability_statuses": list(Config.AVAILABILITY_STATUSES),
                "has_admin": admin_exists(db),
            }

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
            featured_list = []
            for r in featured:
                d = dict(r)
                pal = cover_palette(d["title"])
                d["cover_url"] = cover_url_for(d.get("cover_image", ""))
                d["palette_bg"] = pal["bg"]
                d["palette_ink"] = pal["ink"]
                featured_list.append(d)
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
                "has_admin": admin_exists(db),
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

        if action == "book_details":
            bid = int(payload["book_id"])
            book = row_to_dict(db.execute("SELECT * FROM Books WHERE book_id = ?", (bid,)).fetchone())
            if not book:
                return {"error": "not_found", "status": 404}
            pal = cover_palette(book["title"])
            book["cover_url"] = cover_url_for(book.get("cover_image", ""))
            book["palette_bg"] = pal["bg"]
            book["palette_ink"] = pal["ink"]
            related = []
            for r in db.execute(
                "SELECT * FROM Books WHERE category = ? AND book_id != ? ORDER BY title ASC LIMIT 4",
                (book["category"], bid),
            ).fetchall():
                d = dict(r)
                p = cover_palette(d["title"])
                d["cover_url"] = cover_url_for(d.get("cover_image", ""))
                d["palette_bg"] = p["bg"]
                d["palette_ink"] = p["ink"]
                related.append(d)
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
            return {"book": book, "related_books": related, "active_borrowing": active_borrowing}

        if action == "borrow_book":
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in to borrow a textbook."}
            bid = int(payload["book_id"])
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
                (bid, int(uid)),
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
                "INSERT INTO Borrowings (user_id, book_id, request_date, status, notes) VALUES (?, ?, ?, 'Pending', ?)",
                (int(uid), bid, today, notes),
            )
            db.execute("COMMIT")
            return {
                "ok": True,
                "borrowing_id": cur.lastrowid,
                "message": f"Borrow request #{cur.lastrowid} submitted for '{book['title']}'. The librarian will review availability before approving and issuing it (14-day loan).",
            }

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
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in to list a textbook."}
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
                except ValueError as err:
                    return {"ok": False, "status": 400, "message": str(err)}
            cur = db.execute(
                """
                INSERT INTO Exchange_Listings (
                    user_id, title, author, category, description,
                    condition, preferred_exchange, image, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available')
                """,
                (int(uid), title[:180], author[:140], category[:80], description[:1500], condition, preferred, image),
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
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in to request an exchange."}
            lid = int(payload["listing_id"])
            listing = db.execute(
                "SELECT el.*, u.full_name AS owner_name FROM Exchange_Listings el JOIN Users u ON u.user_id = el.user_id WHERE el.listing_id = ?",
                (lid,),
            ).fetchone()
            if not listing or listing["status"] == "Removed":
                return {"ok": False, "status": 404, "message": "Listing not found."}
            if int(listing["user_id"]) == int(uid):
                return {"ok": False, "status": 400, "message": "You cannot request an exchange for your own book listing."}
            if listing["status"] != "Available":
                return {"ok": False, "status": 400, "message": "This textbook is no longer available for exchange."}
            offered_raw = str(payload.get("offered_book_id") or "").strip()
            offered_id = int(offered_raw) if offered_raw.isdigit() else None
            message = (payload.get("message") or "").strip()[:600]
            if offered_id is not None:
                owned = db.execute(
                    "SELECT 1 FROM Exchange_Listings WHERE listing_id = ? AND user_id = ? AND status = 'Available'",
                    (offered_id, int(uid)),
                ).fetchone()
                if not owned:
                    return {"ok": False, "status": 400, "message": "Please choose one of your own available books to offer."}
            dup = db.execute(
                "SELECT 1 FROM Exchange_Requests WHERE listing_id = ? AND requester_id = ? AND status IN ('Pending', 'Accepted') LIMIT 1",
                (lid, int(uid)),
            ).fetchone()
            if dup:
                return {"ok": False, "status": 400, "message": "You already have an active exchange request for this listing."}
            cur = db.execute(
                "INSERT INTO Exchange_Requests (listing_id, requester_id, offered_book_id, message, request_date, status) VALUES (?, ?, ?, ?, ?, 'Pending')",
                (lid, int(uid), offered_id, message, datetime.now().strftime("%Y-%m-%d")),
            )
            return {"ok": True, "request_id": cur.lastrowid, "message": f"Exchange request sent to {listing['owner_name']}. Track it in My Exchange."}

        if action == "exchange_report":
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in to report a listing."}
            lid = int(payload["listing_id"])
            reason = (payload.get("reason") or "Reported for review by student.").strip()[:300]
            row = db.execute("SELECT title FROM Exchange_Listings WHERE listing_id = ?", (lid,)).fetchone()
            if not row:
                return {"ok": False, "status": 404, "message": "Listing not found."}
            db.execute("UPDATE Exchange_Listings SET is_reported = 1, report_reason = ? WHERE listing_id = ?", (reason, lid))
            return {"ok": True, "message": "Thank you. This listing has been flagged for librarian review."}

        if action == "exchange_respond":
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in."}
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
            if int(req["owner_id"]) != int(uid):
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
            uid = payload.get("user_id")
            if not uid:
                return {"ok": False, "status": 401, "message": "Please sign in."}
            rid = int(payload["request_id"])
            db.execute("BEGIN IMMEDIATE")
            req = db.execute(
                "SELECT er.*, el.user_id AS owner_id, el.title FROM Exchange_Requests er JOIN Exchange_Listings el ON el.listing_id = er.listing_id WHERE er.request_id = ?",
                (rid,),
            ).fetchone()
            if not req:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Request not found."}
            uid_i = int(uid)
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
                return {"ok": False, "status": 400, "message": "Please enter a valid email address."}
            if phone and not PHONE_RE.match(phone):
                return {"ok": False, "status": 400, "message": "Please enter a valid phone number (7–20 digits)."}
            if len(password) < 8 or password != confirm:
                return {"ok": False, "status": 400, "message": "Passwords must match and be at least 8 characters long."}
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT user_id, password_hash FROM Users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()
            if existing:
                if existing["password_hash"] == "!CLAIM_REQUIRED":
                    db.execute("UPDATE Users SET full_name=?, phone=?, password_hash=? WHERE user_id=?", (full_name[:120], phone[:20], hash_password(password), existing["user_id"]))
                    user_id = existing["user_id"]
                else:
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "A student account with that email address already exists."}
            else:
                user_id = db.execute("INSERT INTO Users (full_name, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'user')", (full_name[:120], email[:160], phone[:20], hash_password(password))).lastrowid
            db.execute("COMMIT")
            user = row_to_dict(db.execute("SELECT user_id, full_name, email, username, phone, role FROM Users WHERE user_id = ?", (user_id,)).fetchone())
            return {"ok": True, "user": user, "message": f"Welcome to BookBridge CSE, {full_name}!"}

        if action == "login":
            email = (payload.get("email") or "").strip().lower()
            password = payload.get("password") or ""
            user = db.execute("SELECT * FROM Users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()
            if not user or not verify_password(user["password_hash"], password):
                return {"ok": False, "status": 401, "message": "Invalid student email or password."}
            safe_user = {"user_id": user["user_id"], "full_name": user["full_name"], "email": user["email"], "username": user["username"], "phone": user["phone"], "role": user["role"]}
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
            safe_user = {"user_id": user["user_id"], "full_name": user["full_name"], "email": user["email"], "username": user["username"], "phone": user["phone"], "role": user["role"]}
            return {"ok": True, "user": safe_user, "message": f"Welcome to the Librarian Console, {user['full_name']}."}

        if action == "dashboard":
            uid = int(payload["user_id"])
            borrowings = rows_to_list(db.execute(
                "SELECT br.*, b.title, b.author, b.category, b.cover_image FROM Borrowings br JOIN Books b ON b.book_id = br.book_id WHERE br.user_id = ? ORDER BY br.borrowing_id DESC",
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
                "listings": listings,
                "incoming": incoming,
                "outgoing": outgoing,
            }

        if action == "update_profile":
            uid = int(payload["user_id"])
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
                return {"ok": False, "status": 403, "locked": True, "message": "A librarian account is already configured."}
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
                return {"ok": False, "status": 403, "locked": True, "message": "Librarian setup is already complete."}
            try:
                cur = db.execute(
                    "INSERT INTO Users (full_name, email, username, phone, password_hash, role) VALUES (?, ?, ?, ?, ?, 'admin')",
                    (full_name[:120], email[:160], username or None, phone[:20], hash_password(password)),
                )
                db.execute("COMMIT")
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 400, "message": "That email or username is already in use."}
            user = row_to_dict(db.execute("SELECT user_id, full_name, email, username, phone, role FROM Users WHERE user_id = ?", (cur.lastrowid,)).fetchone())
            return {"ok": True, "user": user, "message": "Librarian account created successfully."}

        if action == "admin_data":
            section = (payload.get("section") or "overview").strip()
            q = (payload.get("q") or "").strip()
            edit_id = payload.get("edit_book")
            edit_book = row_to_dict(db.execute("SELECT * FROM Books WHERE book_id = ?", (int(edit_id),)).fetchone()) if edit_id and str(edit_id).isdigit() else None
            stats = {
                "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
                "available_books": db.execute("SELECT COUNT(*) FROM Books WHERE availability_status IN ('Available', 'Partially Available')").fetchone()[0],
                "borrowed_books": db.execute("SELECT COALESCE(SUM(borrowed_copies), 0) FROM Books").fetchone()[0],
                "reserved_books": db.execute("SELECT COALESCE(SUM(reserved_copies), 0) FROM Books").fetchone()[0],
                "pending_borrow_requests": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Pending'").fetchone()[0],
                "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
                "active_exchange_listings": db.execute("SELECT COUNT(*) FROM Exchange_Listings WHERE status = 'Available'").fetchone()[0],
                "pending_exchange_requests": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Pending'").fetchone()[0],
                "total_copies": db.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
                "available_copies": db.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0],
            }
            books = rows_to_list(db.execute("SELECT * FROM Books ORDER BY book_id ASC").fetchall())
            if q and section in ("issued", "returns"):
                like = f"%{q}%"
                issued_books = rows_to_list(db.execute(
                    """
                    SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
                    FROM Borrowings br JOIN Books b ON b.book_id = br.book_id JOIN Users u ON u.user_id = br.user_id
                    WHERE br.status IN ('Issued', 'Borrowed') AND (u.full_name LIKE ? OR b.title LIKE ?)
                    ORDER BY br.due_date ASC, br.borrowing_id DESC
                    """,
                    (like, like),
                ).fetchall())
            else:
                issued_books = rows_to_list(db.execute(
                    """
                    SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
                    FROM Borrowings br JOIN Books b ON b.book_id = br.book_id JOIN Users u ON u.user_id = br.user_id
                    WHERE br.status IN ('Issued', 'Borrowed')
                    ORDER BY br.due_date ASC, br.borrowing_id DESC
                    """
                ).fetchall())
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
                "exchange_listings": exchange_listings,
                "exchange_requests": exchange_requests,
                "students": students,
                "messages": messages,
                "categories": Config.CATEGORIES,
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
                except ValueError as err:
                    return {"ok": False, "status": 400, "message": str(err)}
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
                except ValueError as err:
                    return {"ok": False, "status": 400, "message": str(err)}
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
            due_iso = (today + timedelta(days=Config.LOAN_DURATION_DAYS)).strftime("%Y-%m-%d")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT br.*, b.title, b.total_copies, b.available_copies, b.reserved_copies, b.borrowed_copies FROM Borrowings br JOIN Books b ON b.book_id = br.book_id WHERE br.borrowing_id = ?",
                (brid,),
            ).fetchone()
            if not row:
                db.execute("ROLLBACK")
                return {"ok": False, "status": 404, "message": "Borrowing record not found."}
            bid = row["book_id"]
            avail, resv, brwd, total = int(row["available_copies"]), int(row["reserved_copies"]), int(row["borrowed_copies"]), int(row["total_copies"])
            st = row["status"]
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
                db.execute("UPDATE Borrowings SET status='Approved', admin_notes='Approved; ready for issue.' WHERE borrowing_id=?", (brid,))
                msg = f"Approved borrowing request #{brid}."
            elif act == "issue":
                if st not in ("Approved", "Pending"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Only Approved or Pending requests can be issued."}
                if st == "Pending":
                    if avail <= 0:
                        db.execute("ROLLBACK")
                        return {"ok": False, "status": 400, "message": "No physical copies available to issue."}
                    new_avail, new_resv, new_brwd = avail - 1, resv, brwd + 1
                else:
                    new_avail, new_resv, new_brwd = avail, max(0, resv - 1), brwd + 1
                bst = compute_availability_status(new_avail, total, new_resv, new_brwd)
                db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, new_brwd, bst, bid))
                db.execute("UPDATE Borrowings SET status='Issued', borrow_date=?, due_date=?, admin_notes='Issued (14-day loan).' WHERE borrowing_id=?", (today_iso, due_iso, brid))
                msg = f"Issued '{row['title']}' (due {due_iso})."
            elif act == "return":
                if st not in ("Issued", "Borrowed"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Only Issued books can be marked returned."}
                new_brwd = max(0, brwd - 1)
                new_avail = min(total - resv - new_brwd, avail + 1)
                bst = compute_availability_status(new_avail, total, resv, new_brwd)
                db.execute("UPDATE Books SET available_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_brwd, bst, bid))
                db.execute("UPDATE Borrowings SET status='Returned', return_date=?, admin_notes='Returned and verified.' WHERE borrowing_id=?", (today_iso, brid))
                msg = f"Marked '{row['title']}' as Returned."
            else:
                if st not in ("Pending", "Approved"):
                    db.execute("ROLLBACK")
                    return {"ok": False, "status": 400, "message": "Cannot reject an issued or returned record."}
                if st == "Approved" and resv > 0:
                    new_resv, new_avail = resv - 1, min(total, avail + 1)
                    bst = compute_availability_status(new_avail, total, new_resv, brwd)
                    db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
                db.execute("UPDATE Borrowings SET status='Rejected', admin_notes='Rejected by librarian.' WHERE borrowing_id=?", (brid,))
                msg = f"Rejected borrowing request #{brid}."
            db.execute("COMMIT")
            return {"ok": True, "message": msg}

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
