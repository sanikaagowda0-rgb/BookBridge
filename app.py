import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from backend.auth import (
    admin_required,
    generate_csrf_token,
    hash_password,
    login_required,
    verify_csrf_token,
    verify_password,
)
from backend.config import Config
from backend.database import compute_availability_status, get_connection, init_database

app = Flask(__name__)
app.config.from_object(Config)

os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
os.makedirs(os.path.dirname(app.config["DATABASE_PATH"]), exist_ok=True)

init_database()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,40}$")

# Warm editorial cloth-bound palettes (forest green, deep pine, sage, antique bronze, charcoal)
COVER_PALETTES = [
    ("#1B4332", "#F4EFE2"),
    ("#264638", "#EFE9D8"),
    ("#2F5241", "#F5F0E3"),
    ("#3D4B3B", "#F2ECDF"),
    ("#5C4B2C", "#F6F1E6"),
    ("#2B3A32", "#EDE6D4"),
]


# ---------------------------------------------------------------------------
# Database Connection & Request Lifecycle
# ---------------------------------------------------------------------------

def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = get_connection()
    return g.db


@app.teardown_appcontext
def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def before_request_hook() -> None:
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if not verify_csrf_token():
            abort(400, description="Invalid or expired form token. Please refresh and try again.")

    g.user = None
    user_id = session.get("user_id")
    if user_id:
        row = get_db().execute(
            "SELECT user_id, full_name, email, username, phone, role, created_at FROM Users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row:
            g.user = row
        else:
            session.pop("user_id", None)


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


# ---------------------------------------------------------------------------
# Helpers & Template Context
# ---------------------------------------------------------------------------

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in app.config["ALLOWED_EXTENSIONS"]


def save_image_upload(file_storage) -> str:
    if not file_storage or not file_storage.filename:
        return ""
    cleaned = secure_filename(file_storage.filename)
    if not cleaned or not allowed_file(cleaned):
        raise ValueError("Only PNG, JPG, JPEG, or WEBP images are allowed.")
    ext = cleaned.rsplit(".", 1)[1].lower()
    unique_name = f"{uuid.uuid4().hex}.{ext}"
    root = os.path.realpath(app.config["UPLOAD_FOLDER"])
    dest = os.path.realpath(os.path.join(root, unique_name))
    if not dest.startswith(root + os.sep):
        raise ValueError("Invalid upload path.")
    file_storage.save(dest)
    return f"uploads/{unique_name}"


def cover_url_for(image_path: str) -> str:
    if not image_path:
        return ""
    cleaned = image_path.strip().lstrip("/")
    if cleaned.startswith("static/"):
        return url_for("static", filename=cleaned[len("static/"):])
    if cleaned.startswith("uploads/"):
        return url_for("uploaded_file", filename=cleaned[len("uploads/"):])
    return ""


def cover_palette(seed_text: str) -> dict:
    total = sum(ord(ch) for ch in (seed_text or "BookBridge"))
    bg, ink = COVER_PALETTES[total % len(COVER_PALETTES)]
    return {"bg": bg, "ink": ink}


def admin_exists() -> bool:
    return get_db().execute("SELECT 1 FROM Users WHERE role = 'admin' LIMIT 1").fetchone() is not None


def safe_next_url(target: str, fallback: str) -> str:
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return fallback


def compute_category_counts(db: sqlite3.Connection) -> dict:
    raw = db.execute("SELECT category, COUNT(*) FROM Books GROUP BY category").fetchall()
    counts = {c: 0 for c in app.config["CATEGORIES"]}
    for cat, cnt in raw:
        if cat in counts:
            counts[cat] += cnt
    return counts


def query_books(search: str = "", category: str = "", availability: str = "", sort: str = "az"):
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
    if availability in app.config["AVAILABILITY_STATUSES"]:
        clauses.append("availability_status = ?")
        params.append(availability)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_map = {
        "az": "title ASC",
        "za": "title DESC",
        "newest": "book_id DESC",
        "id": "book_id ASC",
        "year": "COALESCE(publication_year, 0) DESC, title ASC",
    }
    return get_db().execute(
        f"SELECT * FROM Books {where_sql} ORDER BY {order_map.get(sort, 'title ASC')}",
        params,
    ).fetchall()


@app.context_processor
def inject_globals():
    return {
        "csrf_token": generate_csrf_token,
        "current_user": g.user,
        "categories": app.config["CATEGORIES"],
        "conditions": app.config["BOOK_CONDITIONS"],
        "availability_statuses": app.config["AVAILABILITY_STATUSES"],
        "cover_url_for": cover_url_for,
        "cover_palette": cover_palette,
        "has_admin": admin_exists(),
        "current_year": datetime.now().year,
    }


# ---------------------------------------------------------------------------
# Public CSE Library Routes
# ---------------------------------------------------------------------------

@app.route("/uploads/<path:filename>")
def uploaded_file(filename: str):
    root = os.path.realpath(app.config["UPLOAD_FOLDER"])
    target = os.path.realpath(os.path.join(root, filename))
    if not target.startswith(root + os.sep):
        abort(404)
    return send_from_directory(root, filename)


@app.route("/")
def index():
    db = get_db()
    featured_books = db.execute(
        "SELECT * FROM Books WHERE is_featured = 1 ORDER BY title ASC LIMIT 8"
    ).fetchall()
    if len(featured_books) < 8:
        featured_books = db.execute("SELECT * FROM Books ORDER BY book_id ASC LIMIT 8").fetchall()

    recent_exchanges = db.execute(
        """
        SELECT el.*, u.full_name AS owner_name
        FROM Exchange_Listings el
        JOIN Users u ON u.user_id = el.user_id
        WHERE el.status = 'Available'
        ORDER BY el.listing_id DESC LIMIT 4
        """
    ).fetchall()

    stats = {
        "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
        "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
        "available_books": db.execute("SELECT COUNT(*) FROM Books WHERE available_copies > 0").fetchone()[0],
        "successful_exchanges": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Completed'").fetchone()[0],
    }

    return render_template(
        "index.html",
        featured_books=featured_books,
        recent_exchanges=recent_exchanges,
        category_counts=compute_category_counts(db),
        stats=stats,
    )


@app.route("/explore")
def explore():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    availability = request.args.get("availability", "").strip()
    sort = request.args.get("sort", "az").strip()
    books = query_books(search=q, category=category, availability=availability, sort=sort)
    return render_template(
        "explore.html",
        books=books,
        search=q,
        selected_category=category,
        selected_availability=availability,
        selected_sort=sort,
    )


@app.route("/api/books")
def api_books():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    availability = request.args.get("availability", "").strip()
    sort = request.args.get("sort", "az").strip()
    rows = query_books(search=q, category=category, availability=availability, sort=sort)
    items = []
    for row in rows:
        pal = cover_palette(row["title"])
        items.append({
            "book_id": row["book_id"],
            "title": row["title"],
            "author": row["author"],
            "category": row["category"],
            "availability_status": row["availability_status"],
            "available_copies": row["available_copies"],
            "total_copies": row["total_copies"],
            "cover_url": cover_url_for(row["cover_image"]),
            "palette_bg": pal["bg"],
            "palette_ink": pal["ink"],
            "detail_url": url_for("book_details", book_id=row["book_id"]),
            "borrow_url": url_for("book_details", book_id=row["book_id"]),
        })
    return jsonify({"count": len(items), "books": items})


@app.route("/books/<int:book_id>")
def book_details(book_id: int):
    db = get_db()
    book = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not book:
        abort(404)
    related_books = db.execute(
        "SELECT * FROM Books WHERE category = ? AND book_id != ? ORDER BY title ASC LIMIT 4",
        (book["category"], book_id),
    ).fetchall()
    active_borrowing = None
    if g.user:
        active_borrowing = db.execute(
            """
            SELECT * FROM Borrowings
            WHERE book_id = ? AND user_id = ? AND status IN ('Pending', 'Approved', 'Issued', 'Borrowed')
            ORDER BY borrowing_id DESC LIMIT 1
            """,
            (book_id, g.user["user_id"]),
        ).fetchone()
    return render_template(
        "book_details.html",
        book=book,
        related_books=related_books,
        active_borrowing=active_borrowing,
    )


@app.route("/books/<int:book_id>/borrow", methods=["POST"])
@login_required
def borrow_book(book_id: int):
    db = get_db()
    notes = request.form.get("notes", "").strip()[:400]
    try:
        db.execute("BEGIN IMMEDIATE")
        book = db.execute(
            "SELECT book_id, title, available_copies, availability_status FROM Books WHERE book_id = ?",
            (book_id,),
        ).fetchone()
        if not book:
            db.execute("ROLLBACK")
            abort(404)
        if int(book["available_copies"]) <= 0:
            db.execute("ROLLBACK")
            flash("Sorry, no physical copies of this textbook are currently available.", "error")
            return redirect(url_for("book_details", book_id=book_id))

        dup = db.execute(
            """
            SELECT borrowing_id, status FROM Borrowings
            WHERE book_id = ? AND user_id = ? AND status IN ('Pending', 'Approved', 'Issued', 'Borrowed')
            LIMIT 1
            """,
            (book_id, g.user["user_id"]),
        ).fetchone()
        if dup:
            db.execute("ROLLBACK")
            flash(f"You already have an active request (#{dup['borrowing_id']} — {dup['status']}) for this textbook.", "warning")
            return redirect(url_for("my_library"))

        today = datetime.now().strftime("%Y-%m-%d")
        cur = db.execute(
            "INSERT INTO Borrowings (user_id, book_id, request_date, status, notes) VALUES (?, ?, ?, 'Pending', ?)",
            (g.user["user_id"], book_id, today, notes),
        )
        db.execute("COMMIT")
        flash(
            f"Borrow request #{cur.lastrowid} submitted for '{book['title']}'. "
            "The librarian will review availability before approving and issuing it (14-day loan).",
            "success",
        )
        return redirect(url_for("my_library"))
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Could not submit your borrowing request. Please try again.", "error")
        return redirect(url_for("book_details", book_id=book_id))


# ---------------------------------------------------------------------------
# Community CSE Book Exchange Routes
# ---------------------------------------------------------------------------

@app.route("/exchange")
def exchange():
    db = get_db()
    q = request.args.get("q", "").strip()
    cat = request.args.get("category", "").strip()
    cond = request.args.get("condition", "").strip()

    clauses = ["el.status = 'Available'"]
    params = []
    if q:
        like = f"%{q}%"
        clauses.append("(el.title LIKE ? OR el.author LIKE ? OR el.category LIKE ?)")
        params.extend([like, like, like])
    if cat and cat.lower() != "all":
        clauses.append("LOWER(el.category) = LOWER(?)")
        params.append(cat)
    if cond in app.config["BOOK_CONDITIONS"]:
        clauses.append("el.condition = ?")
        params.append(cond)

    listings = db.execute(
        f"""
        SELECT el.*, u.full_name AS owner_name
        FROM Exchange_Listings el
        JOIN Users u ON u.user_id = el.user_id
        WHERE {' AND '.join(clauses)}
        ORDER BY el.listing_id DESC
        """,
        params,
    ).fetchall()

    return render_template(
        "exchange.html",
        listings=listings,
        search=q,
        selected_category=cat,
        selected_condition=cond,
    )


@app.route("/exchange/list", methods=["GET", "POST"])
@login_required
def list_exchange_book():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        author = request.form.get("author", "").strip()
        category = request.form.get("category", "").strip()
        description = request.form.get("description", "").strip()
        condition = request.form.get("condition", "Good").strip()
        preferred = request.form.get("preferred_exchange", "").strip()[:200]

        if not title or not author or not category or not description:
            flash("Title, author, CSE category, and description are required.", "error")
            return render_template("exchange_new.html", form=request.form), 400
        if category not in app.config["CATEGORIES"]:
            flash("Please choose a valid CSE category.", "error")
            return render_template("exchange_new.html", form=request.form), 400
        if condition not in app.config["BOOK_CONDITIONS"]:
            condition = "Good"

        try:
            image = save_image_upload(request.files.get("image"))
        except ValueError as err:
            flash(str(err), "error")
            return render_template("exchange_new.html", form=request.form), 400

        cur = get_db().execute(
            """
            INSERT INTO Exchange_Listings (
                user_id, title, author, category, description,
                condition, preferred_exchange, image, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available')
            """,
            (g.user["user_id"], title[:180], author[:140], category[:80], description[:1500],
             condition, preferred, image),
        )
        flash(f"Listed '{title}' on the CSE Book Exchange.", "success")
        return redirect(url_for("exchange_details", listing_id=cur.lastrowid))

    return render_template("exchange_new.html", form={})


@app.route("/exchange/<int:listing_id>", methods=["GET", "POST"])
def exchange_details(listing_id: int):
    db = get_db()
    listing = db.execute(
        """
        SELECT el.*, u.full_name AS owner_name, u.email AS owner_email
        FROM Exchange_Listings el
        JOIN Users u ON u.user_id = el.user_id
        WHERE el.listing_id = ?
        """,
        (listing_id,),
    ).fetchone()
    if not listing or listing["status"] == "Removed":
        abort(404)

    my_listings = []
    existing_request = None
    if g.user:
        my_listings = db.execute(
            """
            SELECT listing_id, title, author, condition
            FROM Exchange_Listings
            WHERE user_id = ? AND status = 'Available' AND listing_id != ?
            ORDER BY listing_id DESC
            """,
            (g.user["user_id"], listing_id),
        ).fetchall()
        existing_request = db.execute(
            """
            SELECT * FROM Exchange_Requests
            WHERE listing_id = ? AND requester_id = ? AND status IN ('Pending', 'Accepted')
            LIMIT 1
            """,
            (listing_id, g.user["user_id"]),
        ).fetchone()

    if request.method == "POST":
        if not g.user:
            flash("Please sign in to request a book exchange.", "warning")
            return redirect(url_for("student_login", next=url_for("exchange_details", listing_id=listing_id)))
        if listing["user_id"] == g.user["user_id"]:
            flash("You cannot request an exchange for your own book listing.", "warning")
            return redirect(url_for("exchange_details", listing_id=listing_id))
        if listing["status"] != "Available":
            flash("This textbook is no longer available for exchange.", "error")
            return redirect(url_for("exchange_details", listing_id=listing_id))

        offered_raw = request.form.get("offered_book_id", "").strip()
        offered_id = int(offered_raw) if offered_raw.isdigit() else None
        message = request.form.get("message", "").strip()[:600]

        if offered_id is not None:
            owned = db.execute(
                "SELECT 1 FROM Exchange_Listings WHERE listing_id = ? AND user_id = ? AND status = 'Available'",
                (offered_id, g.user["user_id"]),
            ).fetchone()
            if not owned:
                flash("Please choose one of your own available books to offer.", "error")
                return redirect(url_for("exchange_details", listing_id=listing_id))

        if existing_request:
            flash("You already have an active exchange request for this listing.", "warning")
            return redirect(url_for("my_exchange"))

        db.execute(
            """
            INSERT INTO Exchange_Requests (listing_id, requester_id, offered_book_id, message, request_date, status)
            VALUES (?, ?, ?, ?, ?, 'Pending')
            """,
            (listing_id, g.user["user_id"], offered_id, message, datetime.now().strftime("%Y-%m-%d")),
        )
        flash(f"Exchange request sent to {listing['owner_name']}. Track it in My Exchange.", "success")
        return redirect(url_for("my_exchange"))

    return render_template(
        "exchange_details.html",
        listing=listing,
        my_listings=my_listings,
        existing_request=existing_request,
    )


@app.route("/exchange/<int:listing_id>/report", methods=["POST"])
@login_required
def report_listing(listing_id: int):
    reason = request.form.get("reason", "Reported for review by student.").strip()[:300]
    db = get_db()
    row = db.execute("SELECT title FROM Exchange_Listings WHERE listing_id = ?", (listing_id,)).fetchone()
    if not row:
        abort(404)
    db.execute(
        "UPDATE Exchange_Listings SET is_reported = 1, report_reason = ? WHERE listing_id = ?",
        (reason, listing_id),
    )
    flash("Thank you. This listing has been flagged for librarian review.", "success")
    return redirect(url_for("exchange_details", listing_id=listing_id))


@app.route("/exchange/requests/<int:request_id>/respond", methods=["POST"])
@login_required
def respond_exchange_request(request_id: int):
    action = request.form.get("action", "").strip().lower()
    if action not in ("accept", "reject"):
        abort(400)

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        req = db.execute(
            """
            SELECT er.*, el.user_id AS owner_id, el.title
            FROM Exchange_Requests er
            JOIN Exchange_Listings el ON el.listing_id = er.listing_id
            WHERE er.request_id = ?
            """,
            (request_id,),
        ).fetchone()
        if not req:
            db.execute("ROLLBACK")
            abort(404)
        if req["owner_id"] != g.user["user_id"]:
            db.execute("ROLLBACK")
            abort(403)
        if req["status"] != "Pending":
            db.execute("ROLLBACK")
            flash(f"This request is already {req['status']}.", "warning")
            return redirect(url_for("my_exchange"))

        if action == "accept":
            db.execute("UPDATE Exchange_Requests SET status = 'Accepted' WHERE request_id = ?", (request_id,))
            db.execute("UPDATE Exchange_Listings SET status = 'Pending' WHERE listing_id = ?", (req["listing_id"],))
            db.execute(
                "UPDATE Exchange_Requests SET status = 'Rejected' WHERE listing_id = ? AND request_id != ? AND status = 'Pending'",
                (req["listing_id"], request_id),
            )
            flash(f"Accepted exchange request for '{req['title']}'. Confirm completion after the physical swap.", "success")
        else:
            db.execute("UPDATE Exchange_Requests SET status = 'Rejected' WHERE request_id = ?", (request_id,))
            flash(f"Rejected exchange request #{request_id}.", "success")

        db.execute("COMMIT")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Database error while updating exchange request.", "error")
    return redirect(url_for("my_exchange"))


@app.route("/exchange/requests/<int:request_id>/confirm", methods=["POST"])
@login_required
def confirm_exchange_completion(request_id: int):
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        req = db.execute(
            """
            SELECT er.*, el.user_id AS owner_id, el.title
            FROM Exchange_Requests er
            JOIN Exchange_Listings el ON el.listing_id = er.listing_id
            WHERE er.request_id = ?
            """,
            (request_id,),
        ).fetchone()
        if not req:
            db.execute("ROLLBACK")
            abort(404)

        uid = g.user["user_id"]
        if uid not in (req["owner_id"], req["requester_id"]):
            db.execute("ROLLBACK")
            abort(403)
        if req["status"] != "Accepted":
            db.execute("ROLLBACK")
            flash("Only accepted exchanges can be confirmed complete.", "warning")
            return redirect(url_for("my_exchange"))

        owner_ok = req["owner_confirmed"] or (1 if uid == req["owner_id"] else 0)
        req_ok = req["requester_confirmed"] or (1 if uid == req["requester_id"] else 0)

        if owner_ok and req_ok:
            db.execute(
                "UPDATE Exchange_Requests SET owner_confirmed = 1, requester_confirmed = 1, status = 'Completed' WHERE request_id = ?",
                (request_id,),
            )
            db.execute("UPDATE Exchange_Listings SET status = 'Exchanged' WHERE listing_id = ?", (req["listing_id"],))
            if req["offered_book_id"]:
                db.execute("UPDATE Exchange_Listings SET status = 'Exchanged' WHERE listing_id = ?", (req["offered_book_id"],))
            flash(f"Exchange for '{req['title']}' is now marked Completed by both students!", "success")
        else:
            db.execute(
                "UPDATE Exchange_Requests SET owner_confirmed = ?, requester_confirmed = ? WHERE request_id = ?",
                (owner_ok, req_ok, request_id),
            )
            flash("Your confirmation is saved. Waiting for the other student to confirm completion.", "success")

        db.execute("COMMIT")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Database error while confirming exchange.", "error")
    return redirect(url_for("my_exchange"))


# ---------------------------------------------------------------------------
# Separate Student & Librarian Authentication Routes
# ---------------------------------------------------------------------------

@app.route("/student/register", methods=["GET", "POST"])
@app.route("/register", methods=["GET", "POST"])
def student_register():
    if g.user:
        return redirect(url_for("librarian_dashboard" if g.user["role"] == "admin" else "dashboard"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if len(full_name) < 2:
            flash("Please enter your full name.", "error")
            return render_template("student_register.html", form=request.form), 400
        if not EMAIL_RE.match(email):
            flash("Please enter a valid email address.", "error")
            return render_template("student_register.html", form=request.form), 400
        if phone and not PHONE_RE.match(phone):
            flash("Please enter a valid phone number (7–20 digits).", "error")
            return render_template("student_register.html", form=request.form), 400
        if len(password) < 8 or password != confirm:
            flash("Passwords must match and be at least 8 characters long.", "error")
            return render_template("student_register.html", form=request.form), 400

        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT user_id, password_hash FROM Users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()
            if existing:
                if existing["password_hash"] == "!CLAIM_REQUIRED":
                    db.execute(
                        "UPDATE Users SET full_name=?, phone=?, password_hash=? WHERE user_id=?",
                        (full_name[:120], phone[:20], hash_password(password), existing["user_id"]),
                    )
                    user_id = existing["user_id"]
                else:
                    db.execute("ROLLBACK")
                    flash("A student account with that email address already exists.", "error")
                    return render_template("student_register.html", form=request.form), 400
            else:
                user_id = db.execute(
                    "INSERT INTO Users (full_name, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'user')",
                    (full_name[:120], email[:160], phone[:20], hash_password(password)),
                ).lastrowid
            db.execute("COMMIT")
            session.clear()
            session["user_id"] = user_id
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash(f"Welcome to BookBridge CSE, {full_name}!", "success")
            return redirect(safe_next_url(request.args.get("next", ""), url_for("dashboard")))
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
            flash("An account with that email already exists.", "error")
            return render_template("student_register.html", form=request.form), 400

    return render_template("student_register.html", form={})


@app.route("/student/login", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def student_login():
    if g.user:
        return redirect(url_for("librarian_dashboard" if g.user["role"] == "admin" else "dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM Users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()
        if not user or not verify_password(user["password_hash"], password):
            flash("Invalid student email or password.", "error")
            return render_template("student_login.html", email=email), 401

        session.clear()
        session["user_id"] = user["user_id"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        flash(f"Welcome back, {user['full_name']}!", "success")
        dest = url_for("librarian_dashboard") if user["role"] == "admin" else url_for("dashboard")
        return redirect(safe_next_url(request.args.get("next", ""), dest))

    return render_template("student_login.html", email="")


@app.route("/librarian/login", methods=["GET", "POST"])
@app.route("/admin/login", methods=["GET", "POST"])
def librarian_login():
    if g.user:
        if g.user["role"] == "admin":
            return redirect(url_for("librarian_dashboard"))
        flash("You are signed in as a student. Sign out first to access Librarian Login.", "warning")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute(
            "SELECT * FROM Users WHERE role = 'admin' AND (LOWER(email) = ? OR LOWER(COALESCE(username, '')) = ?)",
            (identifier, identifier),
        ).fetchone()
        if not user or not verify_password(user["password_hash"], password):
            flash("Invalid librarian credentials.", "error")
            return render_template("librarian_login.html", identifier=identifier), 401

        session.clear()
        session["user_id"] = user["user_id"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        flash(f"Welcome to the Librarian Console, {user['full_name']}.", "success")
        return redirect(safe_next_url(request.args.get("next", ""), url_for("librarian_dashboard")))

    return render_template("librarian_login.html", identifier="")


@app.route("/logout", methods=["POST"])
@app.route("/student/logout", methods=["POST"])
@app.route("/librarian/logout", methods=["POST"])
@app.route("/admin/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Student Dashboard
# ---------------------------------------------------------------------------

def _student_dashboard_context(user_id: int):
    db = get_db()
    borrowings = db.execute(
        """
        SELECT br.*, b.title, b.author, b.category, b.cover_image
        FROM Borrowings br
        JOIN Books b ON b.book_id = br.book_id
        WHERE br.user_id = ?
        ORDER BY br.borrowing_id DESC
        """,
        (user_id,),
    ).fetchall()
    listings = db.execute(
        "SELECT * FROM Exchange_Listings WHERE user_id = ? ORDER BY listing_id DESC",
        (user_id,),
    ).fetchall()
    incoming = db.execute(
        """
        SELECT er.*, el.title AS listing_title, el.status AS listing_status,
               u.full_name AS requester_name, u.email AS requester_email,
               off.title AS offered_title
        FROM Exchange_Requests er
        JOIN Exchange_Listings el ON el.listing_id = er.listing_id
        JOIN Users u ON u.user_id = er.requester_id
        LEFT JOIN Exchange_Listings off ON off.listing_id = er.offered_book_id
        WHERE el.user_id = ?
        ORDER BY er.request_id DESC
        """,
        (user_id,),
    ).fetchall()
    outgoing = db.execute(
        """
        SELECT er.*, el.title AS listing_title, el.status AS listing_status,
               u.full_name AS owner_name, off.title AS offered_title
        FROM Exchange_Requests er
        JOIN Exchange_Listings el ON el.listing_id = er.listing_id
        JOIN Users u ON u.user_id = el.user_id
        LEFT JOIN Exchange_Listings off ON off.listing_id = er.offered_book_id
        WHERE er.requester_id = ?
        ORDER BY er.request_id DESC
        """,
        (user_id,),
    ).fetchall()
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


@app.route("/dashboard")
@app.route("/student/dashboard")
@login_required
def dashboard():
    data = _student_dashboard_context(g.user["user_id"])
    return render_template("dashboard.html", tab="overview", **data)


@app.route("/my-books")
@app.route("/my-library")
@login_required
def my_library():
    data = _student_dashboard_context(g.user["user_id"])
    return render_template("dashboard.html", tab="library", **data)


@app.route("/my-exchange")
@login_required
def my_exchange():
    data = _student_dashboard_context(g.user["user_id"])
    return render_template("dashboard.html", tab="exchange", **data)


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip()
        if len(full_name) < 2:
            flash("Full name must be at least 2 characters.", "error")
            return redirect(url_for("profile"))
        if phone and not PHONE_RE.match(phone):
            flash("Enter a valid phone number.", "error")
            return redirect(url_for("profile"))
        get_db().execute(
            "UPDATE Users SET full_name = ?, phone = ? WHERE user_id = ?",
            (full_name[:120], phone[:20], g.user["user_id"]),
        )
        flash("Profile settings updated.", "success")
        return redirect(url_for("profile"))

    data = _student_dashboard_context(g.user["user_id"])
    return render_template("dashboard.html", tab="profile", **data)


# ---------------------------------------------------------------------------
# About & Contact
# ---------------------------------------------------------------------------

@app.route("/about")
def about():
    db = get_db()
    stats = {
        "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
        "registered_students": db.execute("SELECT COUNT(*) FROM Users WHERE role = 'user'").fetchone()[0],
        "successful_exchanges": db.execute("SELECT COUNT(*) FROM Exchange_Requests WHERE status = 'Completed'").fetchone()[0],
        "categories": len(app.config["CATEGORIES"]),
    }
    return render_template("about.html", stats=stats)


@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()

        if len(name) < 2 or not EMAIL_RE.match(email) or not subject or len(message) < 5:
            flash("Please complete all fields with a valid email and message.", "error")
            return render_template("contact.html", form=request.form), 400

        get_db().execute(
            "INSERT INTO Contact_Messages (name, email, subject, message) VALUES (?, ?, ?, ?)",
            (name[:120], email[:160], subject[:160], message[:2000]),
        )
        flash("Thank you for reaching out! Your message has been saved.", "success")
        return redirect(url_for("contact"))

    return render_template("contact.html", form={})


# ---------------------------------------------------------------------------
# Librarian / Administrator Dashboard (10 sidebar sections + logout)
# ---------------------------------------------------------------------------

@app.route("/admin/setup", methods=["GET", "POST"])
@app.route("/librarian/setup", methods=["GET", "POST"])
def admin_setup():
    """One-time librarian account setup route; locks permanently once an admin exists."""
    if admin_exists():
        flash("A librarian account is already configured. Please sign in.", "warning")
        return redirect(url_for("librarian_login"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if len(full_name) < 2 or not EMAIL_RE.match(email) or len(password) < 8 or password != confirm:
            flash("Enter a valid name, email, and matching passwords (at least 8 characters).", "error")
            return render_template("admin_setup.html", form=request.form), 400
        if username and not USERNAME_RE.match(username):
            flash("Username must be 3–40 characters (letters, numbers, dots, underscores, hyphens).", "error")
            return render_template("admin_setup.html", form=request.form), 400

        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM Users WHERE role = 'admin' LIMIT 1").fetchone():
                db.execute("ROLLBACK")
                flash("Librarian setup is already complete.", "warning")
                return redirect(url_for("librarian_login"))
            cur = db.execute(
                "INSERT INTO Users (full_name, email, username, phone, password_hash, role) VALUES (?, ?, ?, ?, ?, 'admin')",
                (full_name[:120], email[:160], username or None, phone[:20], hash_password(password)),
            )
            db.execute("COMMIT")
            session.clear()
            session["user_id"] = cur.lastrowid
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash("Librarian account created successfully.", "success")
            return redirect(url_for("librarian_dashboard"))
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
            flash("That email or username is already in use.", "error")
            return render_template("admin_setup.html", form=request.form), 400

    return render_template("admin_setup.html", form={})


VALID_ADMIN_SECTIONS = {
    "overview", "books", "add-book", "availability",
    "borrow-requests", "issued", "returns", "exchanges",
    "students", "reports",
}


@app.route("/librarian")
@app.route("/admin")
@admin_required
def librarian_dashboard():
    db = get_db()
    section = request.args.get("section", "overview").strip()
    if section not in VALID_ADMIN_SECTIONS:
        section = "overview"
    q = request.args.get("q", "").strip()
    edit_book_id = request.args.get("edit_book", type=int)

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

    books = db.execute("SELECT * FROM Books ORDER BY book_id ASC").fetchall()
    edit_book = db.execute("SELECT * FROM Books WHERE book_id = ?", (edit_book_id,)).fetchone() if edit_book_id else None

    if q and section in ("issued", "returns"):
        like = f"%{q}%"
        issued_books = db.execute(
            """
            SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
            FROM Borrowings br
            JOIN Books b ON b.book_id = br.book_id
            JOIN Users u ON u.user_id = br.user_id
            WHERE br.status IN ('Issued', 'Borrowed') AND (u.full_name LIKE ? OR b.title LIKE ?)
            ORDER BY br.due_date ASC, br.borrowing_id DESC
            """,
            (like, like),
        ).fetchall()
    else:
        issued_books = db.execute(
            """
            SELECT br.*, b.title, b.author, b.category, u.full_name AS student_name, u.email AS student_email
            FROM Borrowings br
            JOIN Books b ON b.book_id = br.book_id
            JOIN Users u ON u.user_id = br.user_id
            WHERE br.status IN ('Issued', 'Borrowed')
            ORDER BY br.due_date ASC, br.borrowing_id DESC
            """
        ).fetchall()

    borrowings = db.execute(
        """
        SELECT br.*, b.title, b.author, b.available_copies, b.total_copies,
               u.full_name AS student_name, u.email AS student_email
        FROM Borrowings br
        JOIN Books b ON b.book_id = br.book_id
        JOIN Users u ON u.user_id = br.user_id
        ORDER BY CASE br.status
            WHEN 'Pending' THEN 0 WHEN 'Approved' THEN 1 WHEN 'Issued' THEN 2 WHEN 'Borrowed' THEN 2 WHEN 'Returned' THEN 3 ELSE 4
        END, br.borrowing_id DESC
        """
    ).fetchall()

    exchange_listings = db.execute(
        """
        SELECT el.*, u.full_name AS owner_name, u.email AS owner_email
        FROM Exchange_Listings el
        JOIN Users u ON u.user_id = el.user_id
        ORDER BY el.is_reported DESC, el.listing_id DESC
        """
    ).fetchall()

    exchange_requests = db.execute(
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
    ).fetchall()

    students = db.execute(
        """
        SELECT u.user_id, u.full_name, u.email, u.phone, u.role, u.created_at,
               (SELECT COUNT(*) FROM Borrowings br WHERE br.user_id = u.user_id) AS borrow_count,
               (SELECT COUNT(*) FROM Borrowings br WHERE br.user_id = u.user_id AND br.status IN ('Issued', 'Borrowed')) AS active_loans,
               (SELECT COUNT(*) FROM Exchange_Listings el WHERE el.user_id = u.user_id) AS listing_count
        FROM Users u WHERE u.role = 'user' ORDER BY u.user_id DESC
        """
    ).fetchall()

    messages = db.execute("SELECT * FROM Contact_Messages ORDER BY message_id DESC").fetchall()

    # Category counts & report aggregations for Overview + Reports charts
    cat_counts = compute_category_counts(db)
    status_breakdown = {
        st: db.execute("SELECT COUNT(*) FROM Books WHERE availability_status = ?", (st,)).fetchone()[0]
        for st in app.config["AVAILABILITY_STATUSES"]
    }
    borrow_status_breakdown = {
        "Pending": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Pending'").fetchone()[0],
        "Approved": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Approved'").fetchone()[0],
        "Issued": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status IN ('Issued', 'Borrowed')").fetchone()[0],
        "Returned": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Returned'").fetchone()[0],
        "Rejected": db.execute("SELECT COUNT(*) FROM Borrowings WHERE status = 'Rejected'").fetchone()[0],
    }

    return render_template(
        "admin.html",
        section=section,
        q=q,
        stats=stats,
        books=books,
        edit_book=edit_book,
        borrowings=borrowings,
        issued_books=issued_books,
        exchange_listings=exchange_listings,
        exchange_requests=exchange_requests,
        students=students,
        messages=messages,
        category_counts=cat_counts,
        status_breakdown=status_breakdown,
        borrow_status_breakdown=borrow_status_breakdown,
    )


@app.route("/admin/books/add", methods=["POST"])
@app.route("/librarian/books/add", methods=["POST"])
@admin_required
def admin_add_book():
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    description = request.form.get("description", "").strip()
    publisher = request.form.get("publisher", "").strip()
    yr_raw = request.form.get("publication_year", "").strip()
    isbn = request.form.get("isbn", "").strip() or None
    copies_raw = request.form.get("total_copies", "1").strip()
    total_copies = max(0, int(copies_raw)) if copies_raw.isdigit() else 1
    is_featured = 1 if request.form.get("is_featured") == "1" else 0

    if not title or not author or not category or not description:
        flash("Title, author, category, and description are required.", "error")
        return redirect(url_for("librarian_dashboard", section="add-book"))
    if category not in app.config["CATEGORIES"]:
        flash("Please choose a valid CSE category.", "error")
        return redirect(url_for("librarian_dashboard", section="add-book"))

    try:
        cover_image = save_image_upload(request.files.get("cover_image"))
    except ValueError as err:
        flash(str(err), "error")
        return redirect(url_for("librarian_dashboard", section="add-book"))

    status = compute_availability_status(total_copies, total_copies, 0, 0)
    get_db().execute(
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
    flash(f"Added '{title}' to the CSE library catalogue.", "success")
    return redirect(url_for("librarian_dashboard", section="books"))


@app.route("/admin/books/<int:book_id>/edit", methods=["POST"])
@app.route("/librarian/books/<int:book_id>/edit", methods=["POST"])
@admin_required
def admin_edit_book(book_id: int):
    db = get_db()
    existing = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not existing:
        abort(404)

    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    description = request.form.get("description", "").strip()
    publisher = request.form.get("publisher", "").strip()
    yr_raw = request.form.get("publication_year", "").strip()
    isbn = request.form.get("isbn", "").strip() or None
    copies_raw = request.form.get("total_copies", str(existing["total_copies"])).strip()
    new_total = int(copies_raw) if copies_raw.isdigit() else int(existing["total_copies"])
    committed = int(existing["reserved_copies"]) + int(existing["borrowed_copies"])
    is_featured = 1 if request.form.get("is_featured") == "1" else 0

    if not title or not author or not category or not description:
        flash("Title, author, category, and description are required.", "error")
        return redirect(url_for("librarian_dashboard", section="books", edit_book=book_id))
    if category not in app.config["CATEGORIES"]:
        flash("Please choose a valid CSE category.", "error")
        return redirect(url_for("librarian_dashboard", section="books", edit_book=book_id))
    if new_total < committed:
        flash(f"Total copies cannot be lower than {committed} (currently issued/reserved).", "error")
        return redirect(url_for("librarian_dashboard", section="books", edit_book=book_id))

    cover_image = existing["cover_image"]
    upload = request.files.get("cover_image")
    if upload and upload.filename:
        try:
            cover_image = save_image_upload(upload)
        except ValueError as err:
            flash(str(err), "error")
            return redirect(url_for("librarian_dashboard", section="books", edit_book=book_id))

    new_avail = new_total - committed
    status = compute_availability_status(new_avail, new_total, existing["reserved_copies"], existing["borrowed_copies"])
    db.execute(
        """
        UPDATE Books SET title=?, author=?, category=?, description=?, publisher=?, publication_year=?,
            isbn=?, cover_image=?, total_copies=?, available_copies=?, availability_status=?, is_featured=?
        WHERE book_id=?
        """,
        (title[:180], author[:140], category[:80], description[:1500], publisher[:120],
         int(yr_raw) if yr_raw.isdigit() else None, isbn, cover_image, new_total, new_avail, status, is_featured, book_id),
    )
    flash(f"Updated '{title}'.", "success")
    return redirect(url_for("librarian_dashboard", section="books"))


@app.route("/admin/books/<int:book_id>/quantity", methods=["POST"])
@app.route("/librarian/books/<int:book_id>/quantity", methods=["POST"])
@admin_required
def admin_update_quantity(book_id: int):
    raw_total = request.form.get("total_copies", "").strip()
    if not raw_total.isdigit():
        flash("Enter a valid non-negative integer for total copies.", "error")
        return redirect(url_for("librarian_dashboard", section="availability"))
    new_total = int(raw_total)
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        book = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
        if not book:
            db.execute("ROLLBACK")
            abort(404)
        committed = int(book["reserved_copies"]) + int(book["borrowed_copies"])
        if new_total < committed:
            db.execute("ROLLBACK")
            flash(f"Cannot reduce '{book['title']}' below {committed} copies currently issued or reserved.", "error")
            return redirect(url_for("librarian_dashboard", section="availability"))
        new_avail = new_total - committed
        new_status = compute_availability_status(new_avail, new_total, book["reserved_copies"], book["borrowed_copies"])
        db.execute(
            "UPDATE Books SET total_copies = ?, available_copies = ?, availability_status = ? WHERE book_id = ?",
            (new_total, new_avail, new_status, book_id),
        )
        db.execute("COMMIT")
        flash(f"Updated '{book['title']}' to {new_avail}/{new_total} copies ({new_status}).", "success")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Could not update book quantity.", "error")
    return redirect(url_for("librarian_dashboard", section="availability"))


@app.route("/admin/books/<int:book_id>/delete", methods=["POST"])
@app.route("/librarian/books/<int:book_id>/delete", methods=["POST"])
@admin_required
def admin_delete_book(book_id: int):
    db = get_db()
    book = db.execute("SELECT title, reserved_copies, borrowed_copies FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not book:
        abort(404)
    if (int(book["reserved_copies"]) + int(book["borrowed_copies"])) > 0:
        flash(f"Cannot delete '{book['title']}' while copies are issued or reserved.", "error")
        return redirect(url_for("librarian_dashboard", section="books"))
    db.execute("DELETE FROM Books WHERE book_id = ?", (book_id,))
    flash(f"Deleted '{book['title']}'.", "success")
    return redirect(url_for("librarian_dashboard", section="books"))


@app.route("/admin/borrowings/<int:borrowing_id>/status", methods=["POST"])
@app.route("/librarian/borrowings/<int:borrowing_id>/status", methods=["POST"])
@admin_required
def admin_update_borrowing(borrowing_id: int):
    action = request.form.get("action", "").strip().lower()
    return_section = request.form.get("return_section", "borrow-requests").strip()
    if return_section not in VALID_ADMIN_SECTIONS:
        return_section = "borrow-requests"
    if action not in ("approve", "reject", "issue", "return"):
        abort(400)

    db = get_db()
    today = datetime.now()
    today_iso = today.strftime("%Y-%m-%d")
    due_iso = (today + timedelta(days=app.config["LOAN_DURATION_DAYS"])).strftime("%Y-%m-%d")
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """
            SELECT br.*, b.title, b.total_copies, b.available_copies, b.reserved_copies, b.borrowed_copies
            FROM Borrowings br JOIN Books b ON b.book_id = br.book_id
            WHERE br.borrowing_id = ?
            """,
            (borrowing_id,),
        ).fetchone()
        if not row:
            db.execute("ROLLBACK")
            abort(404)
        bid = row["book_id"]
        avail, resv, brwd, total = int(row["available_copies"]), int(row["reserved_copies"]), int(row["borrowed_copies"]), int(row["total_copies"])
        st = row["status"]

        if action == "approve":
            if st != "Pending":
                db.execute("ROLLBACK")
                flash("Only Pending requests can be approved.", "warning")
                return redirect(url_for("librarian_dashboard", section=return_section))
            if avail <= 0:
                db.execute("ROLLBACK")
                flash(f"No copies of '{row['title']}' are currently available.", "error")
                return redirect(url_for("librarian_dashboard", section=return_section))
            new_avail, new_resv = avail - 1, resv + 1
            bst = compute_availability_status(new_avail, total, new_resv, brwd)
            db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
            db.execute("UPDATE Borrowings SET status='Approved', admin_notes='Approved; ready for issue.' WHERE borrowing_id=?", (borrowing_id,))
            flash(f"Approved borrowing request #{borrowing_id}.", "success")

        elif action == "issue":
            if st not in ("Approved", "Pending"):
                db.execute("ROLLBACK")
                flash("Only Approved or Pending requests can be issued.", "warning")
                return redirect(url_for("librarian_dashboard", section=return_section))
            if st == "Pending":
                if avail <= 0:
                    db.execute("ROLLBACK")
                    flash("No physical copies available to issue.", "error")
                    return redirect(url_for("librarian_dashboard", section=return_section))
                new_avail, new_resv, new_brwd = avail - 1, resv, brwd + 1
            else:
                new_avail, new_resv, new_brwd = avail, max(0, resv - 1), brwd + 1
            bst = compute_availability_status(new_avail, total, new_resv, new_brwd)
            db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, new_brwd, bst, bid))
            db.execute("UPDATE Borrowings SET status='Issued', borrow_date=?, due_date=?, admin_notes='Issued (14-day loan).' WHERE borrowing_id=?", (today_iso, due_iso, borrowing_id))
            flash(f"Issued '{row['title']}' (due {due_iso}).", "success")

        elif action == "return":
            if st not in ("Issued", "Borrowed"):
                db.execute("ROLLBACK")
                flash("Only Issued books can be marked returned.", "warning")
                return redirect(url_for("librarian_dashboard", section=return_section))
            new_brwd = max(0, brwd - 1)
            new_avail = min(total - resv - new_brwd, avail + 1)
            bst = compute_availability_status(new_avail, total, resv, new_brwd)
            db.execute("UPDATE Books SET available_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_brwd, bst, bid))
            db.execute("UPDATE Borrowings SET status='Returned', return_date=?, admin_notes='Returned and verified.' WHERE borrowing_id=?", (today_iso, borrowing_id))
            flash(f"Marked '{row['title']}' as Returned.", "success")

        elif action == "reject":
            if st not in ("Pending", "Approved"):
                db.execute("ROLLBACK")
                flash("Cannot reject an issued or returned record.", "warning")
                return redirect(url_for("librarian_dashboard", section=return_section))
            if st == "Approved" and resv > 0:
                new_resv, new_avail = resv - 1, min(total, avail + 1)
                bst = compute_availability_status(new_avail, total, new_resv, brwd)
                db.execute("UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?", (new_avail, new_resv, bst, bid))
            db.execute("UPDATE Borrowings SET status='Rejected', admin_notes='Rejected by librarian.' WHERE borrowing_id=?", (borrowing_id,))
            flash(f"Rejected borrowing request #{borrowing_id}.", "success")

        db.execute("COMMIT")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Database error while updating borrowing.", "error")
    return redirect(url_for("librarian_dashboard", section=return_section))


@app.route("/admin/listings/<int:listing_id>/manage", methods=["POST"])
@app.route("/librarian/listings/<int:listing_id>/manage", methods=["POST"])
@admin_required
def admin_manage_listing(listing_id: int):
    action = request.form.get("action", "").strip().lower()
    db = get_db()
    if action == "dismiss":
        db.execute("UPDATE Exchange_Listings SET is_reported = 0, report_reason = '' WHERE listing_id = ?", (listing_id,))
        flash("Dismissed report flag.", "success")
    elif action == "remove":
        db.execute("UPDATE Exchange_Listings SET status = 'Removed', is_reported = 0 WHERE listing_id = ?", (listing_id,))
        flash("Removed exchange listing from public view.", "success")
    return redirect(url_for("librarian_dashboard", section="exchanges"))


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------

@app.errorhandler(400)
def bad_request(err):
    return render_template("error.html", code=400, title="Bad Request", message=getattr(err, "description", "Invalid request.")), 400


@app.errorhandler(403)
def forbidden(_err):
    return render_template("error.html", code=403, title="Access Restricted", message="You do not have permission to access this librarian resource."), 403


@app.errorhandler(404)
def not_found(_err):
    return render_template("error.html", code=404, title="Page Not Found", message="The requested textbook or page could not be found."), 404


@app.errorhandler(413)
def too_large(_err):
    return render_template("error.html", code=413, title="File Too Large", message="Uploaded images must be 5 MB or smaller."), 413


@app.errorhandler(500)
def server_error(_err):
    return render_template("error.html", code=500, title="Server Error", message="Something went wrong. Please try again."), 500


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "0") == "1",
    )
