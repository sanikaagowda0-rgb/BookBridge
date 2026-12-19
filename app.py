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
    generate_csrf_token,
    hash_password,
    librarian_required,
    student_required,
    verify_csrf_token,
    verify_password,
)
from backend.config import Config
from backend.database import (
    compute_availability_status,
    get_connection,
    get_library_settings,
    init_database,
    refresh_overdue_statuses,
)

app = Flask(__name__)
app.config.from_object(Config)

os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
os.makedirs(os.path.dirname(app.config["DATABASE_PATH"]), exist_ok=True)

# Automatically create/migrate database and seed CSE book catalog if missing
init_database(reset=False)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USN_RE = re.compile(r"^[A-Za-z0-9-]{4,20}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Navy & light-blue textbook cloth palettes for books without photo covers
COVER_PALETTES = [
    ("#0F294A", "#E2EEFA"),
    ("#163A63", "#DCEBFA"),
    ("#1E3A5F", "#EFF6FF"),
    ("#234E70", "#E6F1FA"),
    ("#1B314C", "#DBEAFE"),
    ("#122B46", "#E0F2FE"),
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

    g.student = None
    g.librarian = None
    db = get_db()

    student_id = session.get("student_id")
    if student_id:
        row = db.execute(
            "SELECT student_id, full_name, email, usn, department, semester, created_at FROM Students WHERE student_id = ?",
            (student_id,),
        ).fetchone()
        if row:
            g.student = row
        else:
            session.pop("student_id", None)

    librarian_id = session.get("librarian_id")
    if librarian_id:
        row = db.execute(
            "SELECT librarian_id, full_name, email, staff_id, created_at FROM Librarians WHERE librarian_id = ?",
            (librarian_id,),
        ).fetchone()
        if row:
            g.librarian = row
        else:
            session.pop("librarian_id", None)


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


# ---------------------------------------------------------------------------
# Helpers & Template Globals
# ---------------------------------------------------------------------------

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in app.config["ALLOWED_EXTENSIONS"]


def save_cover_upload(file_storage) -> str:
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


def librarian_exists() -> bool:
    return get_db().execute("SELECT 1 FROM Librarians LIMIT 1").fetchone() is not None


def safe_next_url(target: str, fallback: str) -> str:
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return fallback


def parse_nonneg_int(raw: str, default: int = 0) -> int:
    raw = str(raw or "").strip()
    if raw.isdigit():
        return int(raw)
    return default


def parse_iso_date(raw: str, fallback: str) -> str:
    raw = str(raw or "").strip()
    if DATE_RE.match(raw):
        try:
            datetime.strptime(raw, "%Y-%m-%d")
            return raw
        except ValueError:
            pass
    return fallback


def query_books(search: str = "", category: str = "", availability: str = "", sort: str = "az"):
    clauses = []
    params = []
    if search:
        like = f"%{search}%"
        clauses.append("(title LIKE ? OR author LIKE ? OR category LIKE ? OR shelf_location LIKE ?)")
        params.extend([like, like, like, like])
    if category and category.lower() != "all":
        clauses.append("LOWER(category) = LOWER(?)")
        params.append(category)
    if availability in ("Available", "Borrowed", "Unavailable"):
        clauses.append("availability_status = ?")
        params.append(availability)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_map = {
        "az": "title ASC",
        "za": "title DESC",
        "newest": "book_id DESC",
        "year": "COALESCE(publication_year, 0) DESC, title ASC",
        "available": "available_copies DESC, title ASC",
    }
    order_sql = order_map.get(sort, "title ASC")
    return get_db().execute(f"SELECT * FROM Books {where_sql} ORDER BY {order_sql}", params).fetchall()


@app.context_processor
def inject_globals():
    db = get_db()
    return {
        "csrf_token": generate_csrf_token,
        "current_student": g.student,
        "current_librarian": g.librarian,
        "current_admin": g.librarian,  # alias for compatibility
        "categories": app.config["CATEGORIES"],
        "cover_url_for": cover_url_for,
        "cover_palette": cover_palette,
        "has_librarian": librarian_exists(),
        "has_admin": librarian_exists(),
        "library_info": get_library_settings(db),
        "current_year": datetime.now().year,
    }


# ---------------------------------------------------------------------------
# Public Catalog Routes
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
    refresh_overdue_statuses(db)
    featured_books = db.execute(
        "SELECT * FROM Books WHERE is_featured = 1 ORDER BY book_id ASC LIMIT 8"
    ).fetchall()
    if len(featured_books) < 8:
        featured_books = db.execute("SELECT * FROM Books ORDER BY book_id ASC LIMIT 8").fetchall()

    recent_books = db.execute("SELECT * FROM Books ORDER BY book_id DESC LIMIT 4").fetchall()
    cat_counts = dict(db.execute("SELECT category, COUNT(*) FROM Books GROUP BY category").fetchall())
    total_books = db.execute("SELECT COUNT(*) FROM Books").fetchone()[0]
    total_copies = db.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0]
    available_copies = db.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0]
    total_requests = db.execute("SELECT COUNT(*) FROM BorrowRequests").fetchone()[0]

    return render_template(
        "index.html",
        featured_books=featured_books,
        recent_books=recent_books,
        category_counts=cat_counts,
        total_books=total_books,
        total_copies=total_copies,
        available_copies=available_copies,
        total_requests=total_requests,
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
            "publisher": row["publisher"],
            "publication_year": row["publication_year"],
            "total_copies": row["total_copies"],
            "available_copies": row["available_copies"],
            "reserved_copies": row["reserved_copies"],
            "borrowed_copies": row["borrowed_copies"],
            "shelf_location": row["shelf_location"],
            "availability_status": row["availability_status"],
            "cover_url": cover_url_for(row["cover_image"]),
            "palette_bg": pal["bg"],
            "palette_ink": pal["ink"],
            "detail_url": url_for("book_details", book_id=row["book_id"]),
            "borrow_url": url_for("borrow_book", book_id=row["book_id"]),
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
    active_student_request = None
    if g.student:
        active_student_request = db.execute(
            """
            SELECT * FROM BorrowRequests
            WHERE book_id = ? AND student_id = ? AND status IN ('Pending', 'Approved', 'Borrowed', 'Overdue')
            ORDER BY request_id DESC LIMIT 1
            """,
            (book_id, g.student["student_id"]),
        ).fetchone()
    return render_template(
        "book_details.html",
        book=book,
        related_books=related_books,
        active_student_request=active_student_request,
    )


@app.route("/books/<int:book_id>/borrow", methods=["GET", "POST"])
def borrow_book(book_id: int):
    db = get_db()
    book = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not book:
        abort(404)

    if not g.student:
        flash("Please sign in or register as a student to submit a physical borrowing request.", "warning")
        return redirect(url_for("student_login", next=url_for("borrow_book", book_id=book_id)))

    if request.method == "POST":
        notes = request.form.get("notes", "").strip()[:500]
        student = g.student

        try:
            db.execute("BEGIN IMMEDIATE")
            current_book = db.execute(
                "SELECT book_id, title, total_copies, available_copies, shelf_location FROM Books WHERE book_id = ?",
                (book_id,),
            ).fetchone()
            if not current_book or current_book["available_copies"] <= 0:
                db.execute("ROLLBACK")
                flash("Sorry, no physical copies are currently available to request.", "error")
                return redirect(url_for("book_details", book_id=book_id))

            dup = db.execute(
                """
                SELECT request_id, status FROM BorrowRequests
                WHERE book_id = ? AND student_id = ? AND status IN ('Pending', 'Approved', 'Borrowed', 'Overdue')
                LIMIT 1
                """,
                (book_id, student["student_id"]),
            ).fetchone()
            if dup:
                db.execute("ROLLBACK")
                flash(f"You already have an active request (#{dup['request_id']} — {dup['status']}) for this book.", "warning")
                return redirect(url_for("student_dashboard"))

            request_date = datetime.now().strftime("%Y-%m-%d")
            # NOTE: Submitting a request keeps status='Pending' and does NOT decrement available_copies
            # or mark the book as Borrowed. Only the librarian approves and confirms physical handover.
            cur = db.execute(
                """
                INSERT INTO BorrowRequests (
                    book_id, student_id, student_name, student_email, usn,
                    request_date, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?)
                """,
                (
                    book_id,
                    student["student_id"],
                    student["full_name"],
                    student["email"],
                    student["usn"],
                    request_date,
                    notes,
                ),
            )
            request_id = cur.lastrowid
            db.execute(
                """
                INSERT INTO BookTransactions (
                    request_id, book_id, student_id, librarian_id, action_type, notes
                ) VALUES (?, ?, ?, NULL, 'Requested', ?)
                """,
                (request_id, book_id, student["student_id"], f"Online request submitted by {student['usn']} (pending librarian approval)."),
            )
            db.execute("COMMIT")
            flash(
                f"Borrow request #{request_id} submitted for '{current_book['title']}'. "
                "Wait for librarian approval, then visit the college library counter with your ID to collect the book.",
                "success",
            )
            return redirect(url_for("student_dashboard"))
        except sqlite3.Error:
            db.execute("ROLLBACK")
            flash("A database error occurred while submitting your request. Please try again.", "error")
            return render_template("borrow.html", book=book, form=request.form), 500

    return render_template("borrow.html", book=book, form={})


@app.route("/my-books")
def my_books():
    if g.student:
        return redirect(url_for("student_dashboard"))
    db = get_db()
    refresh_overdue_statuses(db)
    email = request.args.get("email", "").strip().lower()
    requests_list = []
    searched = bool(email)
    if email:
        if not EMAIL_RE.match(email):
            flash("Please enter a valid student email address.", "error")
        else:
            requests_list = db.execute(
                """
                SELECT br.*, b.title, b.author, b.category, b.shelf_location, b.cover_image
                FROM BorrowRequests br
                JOIN Books b ON b.book_id = br.book_id
                WHERE LOWER(br.student_email) = LOWER(?)
                ORDER BY br.request_id DESC
                """,
                (email,),
            ).fetchall()
    return render_template("my_books.html", email=email, requests_list=requests_list, searched=searched)


@app.route("/about")
def about():
    db = get_db()
    refresh_overdue_statuses(db)
    stats = {
        "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
        "total_copies": db.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
        "total_categories": len(app.config["CATEGORIES"]),
        "total_students": db.execute("SELECT COUNT(*) FROM Students").fetchone()[0],
        "total_requests": db.execute("SELECT COUNT(*) FROM BorrowRequests").fetchone()[0],
    }
    return render_template("about.html", stats=stats)


# ---------------------------------------------------------------------------
# Student Authentication & Dashboard
# ---------------------------------------------------------------------------

@app.route("/student/register", methods=["GET", "POST"])
def student_register():
    if g.student:
        return redirect(url_for("student_dashboard"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        usn = request.form.get("usn", "").strip().upper()
        department = request.form.get("department", "CSE").strip()[:60] or "CSE"
        semester = request.form.get("semester", "N/A").strip()[:20] or "N/A"
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if len(full_name) < 2:
            flash("Please enter your full name.", "error")
            return render_template("student_register.html", form=request.form), 400
        if not EMAIL_RE.match(email):
            flash("Please enter a valid college email address.", "error")
            return render_template("student_register.html", form=request.form), 400
        if not USN_RE.match(usn):
            flash("Please enter a valid USN (4–20 letters or digits).", "error")
            return render_template("student_register.html", form=request.form), 400
        if len(password) < 8 or password != confirm:
            flash("Passwords must match and be at least 8 characters long.", "error")
            return render_template("student_register.html", form=request.form), 400

        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT student_id, password_hash FROM Students WHERE email = ? OR usn = ? LIMIT 1",
                (email, usn),
            ).fetchone()
            if existing:
                # Allow pre-seeded sample student records without a password to be claimed once
                if existing["password_hash"] == "!CLAIM_REQUIRED":
                    db.execute(
                        """
                        UPDATE Students SET full_name = ?, email = ?, usn = ?,
                            department = ?, semester = ?, password_hash = ?
                        WHERE student_id = ?
                        """,
                        (full_name[:120], email[:160], usn[:20], department, semester,
                         hash_password(password), existing["student_id"]),
                    )
                    student_id = existing["student_id"]
                else:
                    db.execute("ROLLBACK")
                    flash("A student account with that email or USN is already registered.", "error")
                    return render_template("student_register.html", form=request.form), 400
            else:
                cur = db.execute(
                    """
                    INSERT INTO Students (full_name, email, usn, department, semester, password_hash)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (full_name[:120], email[:160], usn[:20], department, semester, hash_password(password)),
                )
                student_id = cur.lastrowid
            db.execute("COMMIT")

            session.pop("student_id", None)
            session["student_id"] = student_id
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash(f"Welcome to BookBridge, {full_name}! You can now submit physical borrowing requests.", "success")
            return redirect(safe_next_url(request.args.get("next", ""), url_for("student_dashboard")))
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
            flash("That email or USN is already registered.", "error")
            return render_template("student_register.html", form=request.form), 400

    return render_template("student_register.html", form={})


@app.route("/student/login", methods=["GET", "POST"])
def student_login():
    if g.student:
        return redirect(url_for("student_dashboard"))

    if request.method == "POST":
        identifier = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        student = get_db().execute(
            "SELECT * FROM Students WHERE LOWER(email) = ? OR LOWER(usn) = ? LIMIT 1",
            (identifier, identifier),
        ).fetchone()
        if not student or not verify_password(student["password_hash"], password):
            flash("Invalid student email/USN or password.", "error")
            return render_template("student_login.html", email=identifier), 401

        session["student_id"] = student["student_id"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        flash(f"Welcome back, {student['full_name']}.", "success")
        return redirect(safe_next_url(request.args.get("next", ""), url_for("student_dashboard")))

    return render_template("student_login.html", email="")


@app.route("/student/logout", methods=["POST"])
def student_logout():
    session.pop("student_id", None)
    session["csrf_token"] = secrets.token_urlsafe(32)
    flash("Signed out of your student account.", "success")
    return redirect(url_for("index"))


@app.route("/student/dashboard")
@student_required
def student_dashboard():
    db = get_db()
    refresh_overdue_statuses(db)
    sid = g.student["student_id"]
    all_reqs = db.execute(
        """
        SELECT br.*, b.title, b.author, b.category, b.shelf_location, b.available_copies, b.total_copies
        FROM BorrowRequests br
        JOIN Books b ON b.book_id = br.book_id
        WHERE br.student_id = ?
        ORDER BY br.request_id DESC
        """,
        (sid,),
    ).fetchall()

    pending = [r for r in all_reqs if r["status"] == "Pending"]
    approved = [r for r in all_reqs if r["status"] == "Approved"]
    borrowed = [r for r in all_reqs if r["status"] in ("Borrowed", "Overdue")]
    history = [r for r in all_reqs if r["status"] in ("Returned", "Rejected")]

    return render_template(
        "student_dashboard.html",
        pending_requests=pending,
        approved_requests=approved,
        borrowed_books=borrowed,
        history_records=history,
        all_requests=all_reqs,
    )


# ---------------------------------------------------------------------------
# Librarian Authentication & Management Console
# ---------------------------------------------------------------------------

@app.route("/librarian/setup", methods=["GET", "POST"])
@app.route("/admin/setup", methods=["GET", "POST"])
def librarian_setup():
    """One-time librarian setup route; locks permanently once a librarian exists."""
    if librarian_exists():
        flash("A librarian account is already configured. Please sign in.", "warning")
        return redirect(url_for("librarian_login"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        staff_id = request.form.get("staff_id", "LIB-01").strip().upper()[:24] or "LIB-01"
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if len(full_name) < 2 or not EMAIL_RE.match(email) or len(password) < 8 or password != confirm:
            flash("Enter a valid name, email, and matching passwords (at least 8 characters).", "error")
            return render_template("admin_setup.html", form=request.form), 400

        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM Librarians LIMIT 1").fetchone():
                db.execute("ROLLBACK")
                flash("Librarian setup is already complete.", "warning")
                return redirect(url_for("librarian_login"))
            cur = db.execute(
                "INSERT INTO Librarians (full_name, email, staff_id, password_hash) VALUES (?, ?, ?, ?)",
                (full_name[:120], email[:160], staff_id, hash_password(password)),
            )
            db.execute("COMMIT")
            session.pop("student_id", None)
            session["librarian_id"] = cur.lastrowid
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash("Librarian account created successfully.", "success")
            return redirect(url_for("librarian_dashboard"))
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
            flash("A librarian account with that email already exists.", "error")
            return render_template("admin_setup.html", form=request.form), 400

    return render_template("admin_setup.html", form={})


@app.route("/librarian/login", methods=["GET", "POST"])
@app.route("/admin/login", methods=["GET", "POST"])
def librarian_login():
    if g.librarian:
        return redirect(url_for("librarian_dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        lib = get_db().execute("SELECT * FROM Librarians WHERE email = ?", (email,)).fetchone()
        if not lib or not verify_password(lib["password_hash"], password):
            flash("Invalid librarian email or password.", "error")
            return render_template("admin_login.html", email=email), 401

        session["librarian_id"] = lib["librarian_id"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        flash(f"Signed in as Librarian {lib['full_name']}.", "success")
        return redirect(safe_next_url(request.args.get("next", ""), url_for("librarian_dashboard")))

    return render_template("admin_login.html", email="")


@app.route("/librarian/logout", methods=["POST"])
@app.route("/admin/logout", methods=["POST"])
def librarian_logout():
    session.pop("librarian_id", None)
    session["csrf_token"] = secrets.token_urlsafe(32)
    flash("Signed out of the Librarian Console.", "success")
    return redirect(url_for("index"))


@app.route("/librarian")
@app.route("/admin")
@librarian_required
def librarian_dashboard():
    db = get_db()
    refresh_overdue_statuses(db)

    tab = request.args.get("tab", "requests")
    edit_book_id = request.args.get("edit_book", type=int)
    status_filter = request.args.get("status", "").strip()

    stats = {
        "total_books": db.execute("SELECT COUNT(*) FROM Books").fetchone()[0],
        "total_copies": db.execute("SELECT COALESCE(SUM(total_copies), 0) FROM Books").fetchone()[0],
        "available_copies": db.execute("SELECT COALESCE(SUM(available_copies), 0) FROM Books").fetchone()[0],
        "reserved_copies": db.execute("SELECT COALESCE(SUM(reserved_copies), 0) FROM Books").fetchone()[0],
        "borrowed_copies": db.execute("SELECT COALESCE(SUM(borrowed_copies), 0) FROM Books").fetchone()[0],
        "pending_requests": db.execute("SELECT COUNT(*) FROM BorrowRequests WHERE status = 'Pending'").fetchone()[0],
        "overdue_books": db.execute("SELECT COUNT(*) FROM BorrowRequests WHERE status = 'Overdue'").fetchone()[0],
    }

    books = db.execute("SELECT * FROM Books ORDER BY book_id DESC").fetchall()
    edit_book = db.execute("SELECT * FROM Books WHERE book_id = ?", (edit_book_id,)).fetchone() if edit_book_id else None

    req_clauses = []
    req_params = []
    if status_filter in app.config["BORROW_STATUSES"]:
        req_clauses.append("br.status = ?")
        req_params.append(status_filter)
    req_where = f"WHERE {' AND '.join(req_clauses)}" if req_clauses else ""

    borrow_requests = db.execute(
        f"""
        SELECT br.*, b.title, b.author, b.category, b.shelf_location,
               b.available_copies, b.reserved_copies, b.borrowed_copies, b.total_copies
        FROM BorrowRequests br
        JOIN Books b ON b.book_id = br.book_id
        {req_where}
        ORDER BY CASE br.status
            WHEN 'Overdue' THEN 0
            WHEN 'Pending' THEN 1
            WHEN 'Approved' THEN 2
            WHEN 'Borrowed' THEN 3
            WHEN 'Returned' THEN 4
            ELSE 5
        END, br.request_id DESC
        """,
        req_params,
    ).fetchall()

    transactions = db.execute(
        """
        SELECT tx.*, b.title, b.shelf_location,
               s.full_name AS student_name, s.usn AS student_usn,
               l.full_name AS librarian_name
        FROM BookTransactions tx
        JOIN Books b ON b.book_id = tx.book_id
        LEFT JOIN Students s ON s.student_id = tx.student_id
        LEFT JOIN Librarians l ON l.librarian_id = tx.librarian_id
        ORDER BY tx.transaction_id DESC
        LIMIT 120
        """
    ).fetchall()

    students = db.execute(
        """
        SELECT s.*,
               (SELECT COUNT(*) FROM BorrowRequests br WHERE br.student_id = s.student_id) AS request_count,
               (SELECT COUNT(*) FROM BorrowRequests br WHERE br.student_id = s.student_id AND br.status IN ('Borrowed', 'Overdue')) AS active_loans
        FROM Students s ORDER BY s.student_id DESC
        """
    ).fetchall()

    settings = get_library_settings(db)
    today_iso = datetime.now().strftime("%Y-%m-%d")
    default_due = (datetime.now() + timedelta(days=int(settings.get("loan_duration_days") or 14))).strftime("%Y-%m-%d")

    return render_template(
        "admin.html",
        tab=tab,
        status_filter=status_filter,
        stats=stats,
        books=books,
        edit_book=edit_book,
        borrow_requests=borrow_requests,
        transactions=transactions,
        students=students,
        today_iso=today_iso,
        default_due=default_due,
    )


@app.route("/librarian/books/add", methods=["POST"])
@app.route("/admin/books/add", methods=["POST"])
@librarian_required
def librarian_add_book():
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    description = request.form.get("description", "").strip()
    publisher = request.form.get("publisher", "").strip() or "Academic Press"
    pub_year_raw = request.form.get("publication_year", "").strip()
    isbn = request.form.get("isbn", "").strip() or None
    shelf_location = request.form.get("shelf_location", "CSE-A1").strip().upper()[:40] or "CSE-A1"
    total_copies = max(0, parse_nonneg_int(request.form.get("total_copies", "3"), 3))
    is_featured = 1 if request.form.get("is_featured") == "1" else 0

    if not title or not author or not category or not description:
        flash("Title, author, category, and description are required.", "error")
        return redirect(url_for("librarian_dashboard", tab="books"))

    pub_year = int(pub_year_raw) if pub_year_raw.isdigit() else None
    try:
        cover_image = save_cover_upload(request.files.get("cover_image"))
    except ValueError as err:
        flash(str(err), "error")
        return redirect(url_for("librarian_dashboard", tab="books"))

    avail_status = compute_availability_status(total_copies, total_copies, 0, 0)
    db = get_db()
    cur = db.execute(
        """
        INSERT INTO Books (
            title, author, category, description, publisher, publication_year, isbn,
            cover_image, total_copies, available_copies, reserved_copies, borrowed_copies,
            shelf_location, availability_status, is_featured
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)
        """,
        (title[:180], author[:140], category[:80], description[:1500], publisher[:120],
         pub_year, isbn, cover_image, total_copies, total_copies, shelf_location, avail_status, is_featured),
    )
    db.execute(
        """
        INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes)
        VALUES (NULL, ?, NULL, ?, 'Inventory Updated', ?)
        """,
        (cur.lastrowid, g.librarian["librarian_id"], f"Added new book with {total_copies} physical copies at {shelf_location}."),
    )
    flash(f"Added '{title}' ({total_copies} copies, shelf {shelf_location}).", "success")
    return redirect(url_for("librarian_dashboard", tab="books"))


@app.route("/librarian/books/<int:book_id>/edit", methods=["POST"])
@app.route("/admin/books/<int:book_id>/edit", methods=["POST"])
@librarian_required
def librarian_edit_book(book_id: int):
    db = get_db()
    existing = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not existing:
        abort(404)

    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    category = request.form.get("category", "").strip()
    description = request.form.get("description", "").strip()
    publisher = request.form.get("publisher", "").strip() or "Academic Press"
    pub_year_raw = request.form.get("publication_year", "").strip()
    isbn = request.form.get("isbn", "").strip() or None
    shelf_location = request.form.get("shelf_location", existing["shelf_location"]).strip().upper()[:40] or existing["shelf_location"]
    new_total = parse_nonneg_int(request.form.get("total_copies", existing["total_copies"]), existing["total_copies"])
    is_featured = 1 if request.form.get("is_featured") == "1" else 0

    if not title or not author or not category or not description:
        flash("Title, author, category, and description are required.", "error")
        return redirect(url_for("librarian_dashboard", tab="books", edit_book=book_id))

    committed = existing["reserved_copies"] + existing["borrowed_copies"]
    if new_total < committed:
        flash(
            f"Total copies cannot be less than {committed} (currently {existing['reserved_copies']} reserved and {existing['borrowed_copies']} borrowed).",
            "error",
        )
        return redirect(url_for("librarian_dashboard", tab="books", edit_book=book_id))

    cover_image = existing["cover_image"]
    upload = request.files.get("cover_image")
    if upload and upload.filename:
        try:
            cover_image = save_cover_upload(upload)
        except ValueError as err:
            flash(str(err), "error")
            return redirect(url_for("librarian_dashboard", tab="books", edit_book=book_id))

    new_available = new_total - committed
    new_status = compute_availability_status(new_available, new_total, existing["reserved_copies"], existing["borrowed_copies"])

    db.execute(
        """
        UPDATE Books SET title=?, author=?, category=?, description=?, publisher=?,
            publication_year=?, isbn=?, cover_image=?, shelf_location=?,
            total_copies=?, available_copies=?, availability_status=?, is_featured=?
        WHERE book_id=?
        """,
        (
            title[:180], author[:140], category[:80], description[:1500], publisher[:120],
            int(pub_year_raw) if pub_year_raw.isdigit() else None, isbn, cover_image, shelf_location,
            new_total, new_available, new_status, is_featured, book_id,
        ),
    )
    if new_total != existing["total_copies"] or shelf_location != existing["shelf_location"]:
        db.execute(
            """
            INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes)
            VALUES (NULL, ?, NULL, ?, 'Inventory Updated', ?)
            """,
            (book_id, g.librarian["librarian_id"], f"Copies updated {existing['total_copies']} -> {new_total}; shelf {shelf_location}."),
        )
    flash(f"Updated '{title}' ({new_available}/{new_total} available).", "success")
    return redirect(url_for("librarian_dashboard", tab="books"))


@app.route("/librarian/books/<int:book_id>/inventory", methods=["POST"])
@app.route("/admin/books/<int:book_id>/availability", methods=["POST"])
@librarian_required
def librarian_update_inventory(book_id: int):
    db = get_db()
    new_total_raw = request.form.get("total_copies", "").strip()
    shelf = request.form.get("shelf_location", "").strip().upper()[:40]

    try:
        db.execute("BEGIN IMMEDIATE")
        book = db.execute("SELECT * FROM Books WHERE book_id = ?", (book_id,)).fetchone()
        if not book:
            db.execute("ROLLBACK")
            abort(404)
        new_total = int(new_total_raw) if new_total_raw.isdigit() else book["total_copies"]
        committed = book["reserved_copies"] + book["borrowed_copies"]
        if new_total < committed:
            db.execute("ROLLBACK")
            flash(f"Cannot set total copies below {committed} (copies currently reserved/borrowed).", "error")
            return redirect(url_for("librarian_dashboard", tab="books"))
        new_available = new_total - committed
        new_shelf = shelf or book["shelf_location"]
        new_status = compute_availability_status(new_available, new_total, book["reserved_copies"], book["borrowed_copies"])
        db.execute(
            "UPDATE Books SET total_copies = ?, available_copies = ?, shelf_location = ?, availability_status = ? WHERE book_id = ?",
            (new_total, new_available, new_shelf, new_status, book_id),
        )
        db.execute(
            """
            INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes)
            VALUES (NULL, ?, NULL, ?, 'Inventory Updated', ?)
            """,
            (book_id, g.librarian["librarian_id"], f"Quantity {book['total_copies']} -> {new_total} (avail {new_available}), shelf {new_shelf}."),
        )
        db.execute("COMMIT")
        flash(f"Updated inventory for '{book['title']}' ({new_available}/{new_total} available).", "success")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Database error while updating inventory.", "error")
    return redirect(url_for("librarian_dashboard", tab="books"))


@app.route("/librarian/books/<int:book_id>/delete", methods=["POST"])
@app.route("/admin/books/<int:book_id>/delete", methods=["POST"])
@librarian_required
def librarian_delete_book(book_id: int):
    db = get_db()
    book = db.execute("SELECT title, reserved_copies, borrowed_copies FROM Books WHERE book_id = ?", (book_id,)).fetchone()
    if not book:
        abort(404)
    if (book["reserved_copies"] + book["borrowed_copies"]) > 0:
        flash(f"Cannot delete '{book['title']}' while physical copies are reserved or borrowed.", "error")
        return redirect(url_for("librarian_dashboard", tab="books"))
    db.execute("DELETE FROM Books WHERE book_id = ?", (book_id,))
    flash(f"Deleted '{book['title']}' from the catalog.", "success")
    return redirect(url_for("librarian_dashboard", tab="books"))


@app.route("/librarian/requests/<int:request_id>/status", methods=["POST"])
@app.route("/admin/requests/<int:request_id>/status", methods=["POST"])
@librarian_required
def librarian_update_request(request_id: int):
    """Atomic 10-step physical lending transitions: approve, reject, handover, return."""
    action = request.form.get("action", "").strip().lower()
    if action == "borrow":
        action = "handover"
    if action not in ("approve", "reject", "handover", "return"):
        abort(400)

    lib_note = request.form.get("librarian_notes", "").strip()[:400]
    db = get_db()
    settings = get_library_settings(db)
    default_days = int(settings.get("loan_duration_days") or app.config["LOAN_DURATION_DAYS"])
    today = datetime.now()
    today_iso = today.strftime("%Y-%m-%d")
    default_due = (today + timedelta(days=default_days)).strftime("%Y-%m-%d")

    try:
        db.execute("BEGIN IMMEDIATE")
        req_row = db.execute(
            """
            SELECT br.*, b.title, b.total_copies, b.available_copies,
                   b.reserved_copies, b.borrowed_copies, b.shelf_location
            FROM BorrowRequests br
            JOIN Books b ON b.book_id = br.book_id
            WHERE br.request_id = ?
            """,
            (request_id,),
        ).fetchone()
        if not req_row:
            db.execute("ROLLBACK")
            abort(404)

        book_id = req_row["book_id"]
        avail = int(req_row["available_copies"])
        resv = int(req_row["reserved_copies"])
        brwd = int(req_row["borrowed_copies"])
        total = int(req_row["total_copies"])
        cur_status = req_row["status"]

        if action == "approve":
            if cur_status != "Pending":
                db.execute("ROLLBACK")
                flash(f"Only Pending requests can be approved (current: {cur_status}).", "warning")
                return redirect(url_for("librarian_dashboard", tab="requests"))
            if avail <= 0:
                db.execute("ROLLBACK")
                flash(f"Cannot approve: 0 physical copies of '{req_row['title']}' are available.", "error")
                return redirect(url_for("librarian_dashboard", tab="requests"))

            new_avail = avail - 1
            new_resv = resv + 1
            new_book_status = compute_availability_status(new_avail, total, new_resv, brwd)
            db.execute(
                "UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?",
                (new_avail, new_resv, new_book_status, book_id),
            )
            db.execute(
                "UPDATE BorrowRequests SET status='Approved', approved_date=?, librarian_notes=? WHERE request_id=?",
                (today_iso, lib_note or "Approved for physical counter collection.", request_id),
            )
            db.execute(
                """
                INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes)
                VALUES (?, ?, ?, ?, 'Approved', ?)
                """,
                (request_id, book_id, req_row["student_id"], g.librarian["librarian_id"],
                 lib_note or f"1 copy reserved for {req_row['usn']} ({new_avail}/{total} left on shelf)."),
            )
            flash(f"Approved request #{request_id}. 1 physical copy reserved for {req_row['student_name']} ({new_avail} left).", "success")

        elif action == "reject":
            if cur_status not in ("Pending", "Approved"):
                db.execute("ROLLBACK")
                flash(f"Cannot reject a request that is already {cur_status}.", "warning")
                return redirect(url_for("librarian_dashboard", tab="requests"))
            if cur_status == "Approved" and resv > 0:
                new_resv = resv - 1
                new_avail = min(total, avail + 1)
                new_book_status = compute_availability_status(new_avail, total, new_resv, brwd)
                db.execute(
                    "UPDATE Books SET available_copies=?, reserved_copies=?, availability_status=? WHERE book_id=?",
                    (new_avail, new_resv, new_book_status, book_id),
                )
            db.execute(
                "UPDATE BorrowRequests SET status='Rejected', librarian_notes=? WHERE request_id=?",
                (lib_note or "Request rejected by librarian.", request_id),
            )
            db.execute(
                """
                INSERT INTO BookTransactions (request_id, book_id, student_id, librarian_id, action_type, notes)
                VALUES (?, ?, ?, ?, 'Rejected', ?)
                """,
                (request_id, book_id, req_row["student_id"], g.librarian["librarian_id"],
                 lib_note or "Request rejected; reserved copy (if any) returned to shelf inventory."),
            )
            flash(f"Rejected request #{request_id}.", "success")

        elif action == "handover":
            if cur_status != "Approved":
                db.execute("ROLLBACK")
                flash("Only Approved requests can be handed over. Approve the request first.", "warning")
                return redirect(url_for("librarian_dashboard", tab="requests"))
            if resv <= 0:
                db.execute("ROLLBACK")
                flash("Inventory mismatch: no reserved copy found for handover.", "error")
                return redirect(url_for("librarian_dashboard", tab="requests"))

            borrow_date = parse_iso_date(request.form.get("borrow_date", ""), today_iso)
            due_date = parse_iso_date(request.form.get("due_date", ""), default_due)
            if due_date < borrow_date:
                db.execute("ROLLBACK")
                flash("Return due date cannot be earlier than the borrowing date.", "error")
                return redirect(url_for("librarian_dashboard", tab="requests"))

            new_resv = resv - 1
            new_brwd = brwd + 1
            new_book_status = compute_availability_status(avail, total, new_resv, new_brwd)
            db.execute(
                "UPDATE Books SET reserved_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?",
                (new_resv, new_brwd, new_book_status, book_id),
            )
            db.execute(
                """
                UPDATE BorrowRequests
                SET status='Borrowed', borrow_date=?, due_date=?, librarian_notes=?
                WHERE request_id=?
                """,
                (borrow_date, due_date, lib_note or "Student ID verified; physical copy handed over.", request_id),
            )
            db.execute(
                """
                INSERT INTO BookTransactions (
                    request_id, book_id, student_id, librarian_id, action_type,
                    borrow_date, due_date, notes
                ) VALUES (?, ?, ?, ?, 'Handed Over', ?, ?, ?)
                """,
                (request_id, book_id, req_row["student_id"], g.librarian["librarian_id"],
                 borrow_date, due_date, lib_note or f"Physical handover verified for {req_row['usn']}."),
            )
            flash(f"Confirmed physical handover of '{req_row['title']}' to {req_row['student_name']} (due {due_date}).", "success")

        elif action == "return":
            if cur_status not in ("Borrowed", "Overdue"):
                db.execute("ROLLBACK")
                flash(f"Only Borrowed or Overdue books can be marked returned (current: {cur_status}).", "warning")
                return redirect(url_for("librarian_dashboard", tab="requests"))

            return_date = parse_iso_date(request.form.get("return_date", ""), today_iso)
            new_brwd = max(0, brwd - 1)
            new_avail = min(total - resv - new_brwd, avail + 1)
            new_book_status = compute_availability_status(new_avail, total, resv, new_brwd)
            db.execute(
                "UPDATE Books SET available_copies=?, borrowed_copies=?, availability_status=? WHERE book_id=?",
                (new_avail, new_brwd, new_book_status, book_id),
            )
            db.execute(
                "UPDATE BorrowRequests SET status='Returned', return_date=?, librarian_notes=? WHERE request_id=?",
                (return_date, lib_note or "Physical copy received and inspected at counter.", request_id),
            )
            db.execute(
                """
                INSERT INTO BookTransactions (
                    request_id, book_id, student_id, librarian_id, action_type,
                    borrow_date, due_date, return_date, notes
                ) VALUES (?, ?, ?, ?, 'Returned', ?, ?, ?, ?)
                """,
                (request_id, book_id, req_row["student_id"], g.librarian["librarian_id"],
                 req_row["borrow_date"], req_row["due_date"], return_date,
                 lib_note or f"Returned physically to counter ({new_avail}/{total} now available)."),
            )
            flash(f"Marked '{req_row['title']}' as Returned. Available copies updated to {new_avail}/{total}.", "success")

        db.execute("COMMIT")
    except sqlite3.Error:
        db.execute("ROLLBACK")
        flash("Database error while processing physical lending action.", "error")

    return redirect(url_for("librarian_dashboard", tab="requests"))


@app.route("/librarian/settings", methods=["POST"])
@librarian_required
def librarian_update_settings():
    banner_text = request.form.get("banner_text", "").strip()[:600]
    opening_hours = request.form.get("opening_hours", "").strip()[:240]
    counter_location = request.form.get("counter_location", "").strip()[:240]
    collection_instructions = request.form.get("collection_instructions", "").strip()[:1000]
    return_instructions = request.form.get("return_instructions", "").strip()[:1000]
    contact_email = request.form.get("contact_email", "").strip().lower()[:160]
    loan_days_raw = request.form.get("loan_duration_days", "14").strip()
    loan_days = int(loan_days_raw) if loan_days_raw.isdigit() else 14
    loan_days = max(1, min(90, loan_days))

    if not banner_text or not opening_hours or not counter_location:
        flash("Library notice, opening hours, and counter location are required.", "error")
        return redirect(url_for("librarian_dashboard", tab="settings"))

    get_db().execute(
        """
        UPDATE LibrarySettings SET
            banner_text=?, opening_hours=?, counter_location=?,
            collection_instructions=?, return_instructions=?,
            contact_email=?, loan_duration_days=?, updated_at=datetime('now')
        WHERE setting_id = 1
        """,
        (banner_text, opening_hours, counter_location, collection_instructions,
         return_instructions, contact_email, loan_days),
    )
    flash("Updated physical college library collection information.", "success")
    return redirect(url_for("librarian_dashboard", tab="settings"))


# ---------------------------------------------------------------------------
# Error Handlers
# ---------------------------------------------------------------------------

@app.errorhandler(400)
def bad_request(err):
    return render_template("error.html", code=400, title="Bad Request", message=getattr(err, "description", "Invalid request.")), 400


@app.errorhandler(403)
def forbidden(_err):
    return render_template("error.html", code=403, title="Access Restricted", message="You must be signed in to access this page."), 403


@app.errorhandler(404)
def not_found(_err):
    return render_template("error.html", code=404, title="Page Not Found", message="The requested book or page could not be found."), 404


@app.errorhandler(413)
def too_large(_err):
    return render_template("error.html", code=413, title="File Too Large", message="Uploaded cover images must be 5 MB or smaller."), 413


@app.errorhandler(500)
def server_error(_err):
    return render_template("error.html", code=500, title="Server Error", message="Something went wrong. Please try again."), 500


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG", "0") == "1",
    )
