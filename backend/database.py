"""SQLite database schema, physical inventory helpers, and CSE catalog seeding.

Tables:
    - Students          (registered student accounts)
    - Books             (catalog + physical copy counts & shelf location)
    - BorrowRequests    (10-step online request -> physical handover -> return lifecycle)
    - Librarians        (separate secure librarian accounts)
    - BookTransactions  (audit ledger of physical requests, approvals, handovers, returns)
    - LibrarySettings   (editable college library collection/return instructions & hours)

Usage:
    python -m backend.database                      # Create/migrate tables and seed if empty
    python -m backend.database --reset              # Rebuild database cleanly
    python -m backend.database --create-librarian   # Create/update librarian account
"""

import argparse
import getpass
import hashlib
import os
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta

from backend.config import Config


def _hash_password(password: str) -> str:
    try:
        from werkzeug.security import generate_password_hash
        return generate_password_hash(password, method="pbkdf2:sha256:600000")
    except ImportError:
        salt = secrets.token_hex(16)
        iterations = 600000
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
        return f"pbkdf2:sha256:{iterations}${salt}${dk.hex()}"


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS Students (
    student_id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    usn TEXT NOT NULL UNIQUE COLLATE NOCASE,
    department TEXT NOT NULL DEFAULT 'CSE',
    semester TEXT NOT NULL DEFAULT 'N/A',
    password_hash TEXT NOT NULL DEFAULT '!CLAIM_REQUIRED',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS Books (
    book_id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    publisher TEXT NOT NULL DEFAULT 'Academic Press',
    publication_year INTEGER,
    isbn TEXT,
    cover_image TEXT DEFAULT '',
    total_copies INTEGER NOT NULL DEFAULT 3 CHECK (total_copies >= 0),
    available_copies INTEGER NOT NULL DEFAULT 3 CHECK (available_copies >= 0),
    reserved_copies INTEGER NOT NULL DEFAULT 0 CHECK (reserved_copies >= 0),
    borrowed_copies INTEGER NOT NULL DEFAULT 0 CHECK (borrowed_copies >= 0),
    shelf_location TEXT NOT NULL DEFAULT 'CSE-A1',
    availability_status TEXT NOT NULL DEFAULT 'Available'
        CHECK (availability_status IN ('Available', 'Borrowed', 'Unavailable')),
    is_featured INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (available_copies + reserved_copies + borrowed_copies <= total_copies)
);

CREATE TABLE IF NOT EXISTS Librarians (
    librarian_id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    staff_id TEXT NOT NULL DEFAULT 'LIB-01',
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS BorrowRequests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL,
    student_id INTEGER NOT NULL,
    student_name TEXT NOT NULL,
    student_email TEXT NOT NULL COLLATE NOCASE,
    usn TEXT NOT NULL,
    request_date TEXT NOT NULL,
    approved_date TEXT,
    borrow_date TEXT,
    due_date TEXT,
    return_date TEXT,
    status TEXT NOT NULL DEFAULT 'Pending'
        CHECK (status IN ('Pending', 'Approved', 'Rejected', 'Borrowed', 'Returned', 'Overdue')),
    notes TEXT DEFAULT '',
    librarian_notes TEXT DEFAULT '',
    FOREIGN KEY (book_id) REFERENCES Books(book_id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES Students(student_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS BookTransactions (
    transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER,
    book_id INTEGER NOT NULL,
    student_id INTEGER,
    librarian_id INTEGER,
    action_type TEXT NOT NULL
        CHECK (action_type IN (
            'Requested',
            'Approved',
            'Rejected',
            'Handed Over',
            'Returned',
            'Marked Overdue',
            'Inventory Updated'
        )),
    borrow_date TEXT,
    due_date TEXT,
    return_date TEXT,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (request_id) REFERENCES BorrowRequests(request_id) ON DELETE SET NULL,
    FOREIGN KEY (book_id) REFERENCES Books(book_id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES Students(student_id) ON DELETE SET NULL,
    FOREIGN KEY (librarian_id) REFERENCES Librarians(librarian_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS LibrarySettings (
    setting_id INTEGER PRIMARY KEY CHECK (setting_id = 1),
    banner_text TEXT NOT NULL,
    opening_hours TEXT NOT NULL,
    counter_location TEXT NOT NULL,
    collection_instructions TEXT NOT NULL,
    return_instructions TEXT NOT NULL,
    contact_email TEXT NOT NULL,
    loan_duration_days INTEGER NOT NULL DEFAULT 14 CHECK (loan_duration_days BETWEEN 1 AND 90),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_books_category ON Books(category);
CREATE INDEX IF NOT EXISTS idx_books_status ON Books(availability_status);
CREATE INDEX IF NOT EXISTS idx_requests_email ON BorrowRequests(student_email);
CREATE INDEX IF NOT EXISTS idx_requests_student ON BorrowRequests(student_id);
CREATE INDEX IF NOT EXISTS idx_requests_book ON BorrowRequests(book_id);
CREATE INDEX IF NOT EXISTS idx_requests_status ON BorrowRequests(status);
CREATE INDEX IF NOT EXISTS idx_tx_book ON BookTransactions(book_id);
CREATE INDEX IF NOT EXISTS idx_tx_student ON BookTransactions(student_id);
CREATE INDEX IF NOT EXISTS idx_tx_created ON BookTransactions(created_at);
"""


# (title, author, category, description, publisher, year, isbn, cover_image, total_copies, shelf_location, is_featured)
SEED_BOOKS = [
    # --- Programming ---
    ("Let Us C", "Yashavant Kanetkar", "C Programming",
     "Clear, beginner-friendly introduction to C covering data types, control flow, functions, pointers, arrays, structures, and file handling with worked examples.",
     "BPB Publications", 2022, "978-9355512901", "", 4, "CSE-PRG-101", 0),
    ("The C Programming Language", "Brian Kernighan and Dennis Ritchie", "C Programming",
     "The classic concise reference written by the creators of C, covering language syntax, pointers, memory management, and the standard library.",
     "Prentice Hall", 1988, "978-0131103627", "", 3, "CSE-PRG-102", 0),
    ("Python Crash Course", "Eric Matthes", "Python Programming",
     "A fast-paced, hands-on introduction to Python programming featuring practical exercises, object-oriented fundamentals, data visualization, and web app basics.",
     "No Starch Press", 2023, "978-1718502703", "static/images/cover_python_blue.jpg", 5, "CSE-PRG-105", 1),
    ("Head First Java", "Kathy Sierra and Bert Bates", "Java Programming",
     "An engaging visual guide to Java and object-oriented design covering classes, collections, generics, exception handling, and multithreading.",
     "O'Reilly Media", 2022, "978-1491910771", "", 3, "CSE-PRG-108", 0),
    ("Java: The Complete Reference", "Herbert Schildt", "Java Programming",
     "Comprehensive desktop reference for Java covering core language syntax, lambdas, modules, streams, concurrency, and standard APIs.",
     "McGraw Hill", 2022, "978-1260463415", "", 4, "CSE-PRG-109", 0),
    ("Eloquent JavaScript", "Marijn Haverbeke", "Web Development",
     "A modern deep dive into writing clear JavaScript covering higher-order functions, asynchronous programming, DOM manipulation, and Node basics.",
     "No Starch Press", 2024, "978-1718504103", "", 3, "CSE-WEB-501", 0),

    # --- Data Structures and Algorithms ---
    ("Data Structures Using C", "Reema Thareja", "Data Structures and Algorithms",
     "Academic textbook tailored for engineering students explaining arrays, linked lists, stacks, queues, trees, graphs, sorting, and searching using C.",
     "Oxford University Press", 2014, "978-0198099307", "", 5, "CSE-DSA-201", 0),
    ("Introduction to Algorithms", "Thomas H. Cormen", "Data Structures and Algorithms",
     "Authoritative textbook (CLRS) providing rigorous analysis of sorting, dynamic programming, greedy methods, graph algorithms, and NP-completeness.",
     "MIT Press", 2022, "978-0262046305", "static/images/cover_dsa_navy.jpg", 4, "CSE-DSA-202", 1),
    ("Data Structures and Algorithms Made Easy", "Narasimha Karumanchi", "Data Structures and Algorithms",
     "Problem-solving handbook with step-by-step solutions and complexity analyses for coding exams, lab vivas, and technical interviews.",
     "CareerMonk", 2016, "978-8193245279", "", 3, "CSE-DSA-204", 0),
    ("Grokking Algorithms", "Aditya Bhargava", "Data Structures and Algorithms",
     "Fully illustrated, approachable guide explaining binary search, recursion, hash tables, breadth-first search, Dijkstra's algorithm, and dynamic programming.",
     "Manning Publications", 2024, "978-1633438538", "", 2, "CSE-DSA-206", 1),

    # --- Database Management Systems ---
    ("Database System Concepts", "Silberschatz", "Database Management Systems",
     "Foundational DBMS textbook covering relational algebra, SQL, ER modeling, normalization, indexing, transaction processing, and concurrency control.",
     "McGraw Hill", 2019, "978-0078022159", "static/images/cover_dbms_clean.jpg", 4, "CSE-DBM-301", 1),
    ("Fundamentals of Database Systems", "Elmasri and Navathe", "Database Management Systems",
     "Thorough academic treatment of database design, relational theory, query optimization, recovery techniques, and distributed databases.",
     "Pearson", 2016, "978-0133970777", "", 3, "CSE-DBM-302", 0),
    ("Learning SQL", "Alan Beaulieu", "Database Management Systems",
     "Practical guide to writing SQL queries, joins, subqueries, grouping, indexes, and analytical window functions across real-world schemas.",
     "O'Reilly Media", 2020, "978-1492057611", "", 3, "CSE-DBM-304", 0),
    ("MongoDB: The Definitive Guide", "Shannon Bradshaw", "Database Management Systems",
     "Hands-on guide to document databases covering schema design, aggregation pipelines, indexing, replication, and sharding with MongoDB.",
     "O'Reilly Media", 2019, "978-1491954461", "", 2, "CSE-DBM-305", 0),

    # --- Core Computer Science ---
    ("Operating System Concepts", "Silberschatz", "Operating Systems",
     "Essential OS text explaining processes, threads, CPU scheduling, deadlocks, memory management, virtual memory, file systems, and security.",
     "Wiley", 2018, "978-1119320913", "", 4, "CSE-OS-401", 1),
    ("Computer Organization and Design", "Patterson and Hennessy", "Computer Organization and Architecture",
     "Explores the hardware-software interface, instruction sets, arithmetic logic, pipelining, cache hierarchies, and multicore processors.",
     "Morgan Kaufmann", 2020, "978-0128201091", "", 3, "CSE-COA-403", 0),
    ("Computer Networks", "Andrew S. Tanenbaum", "Computer Networks",
     "Comprehensive guide to physical, data link, network, transport, and application layers including TCP/IP, routing protocols, and network security.",
     "Pearson", 2021, "978-0136764052", "static/images/cover_networks_sky.jpg", 4, "CSE-NET-405", 1),
    ("Software Engineering", "Ian Sommerville", "Software Engineering",
     "Covers agile methodologies, requirements engineering, system modeling, architecture, software testing, reliability, and project management.",
     "Pearson", 2015, "978-0133943030", "", 3, "CSE-SE-407", 0),
    ("Discrete Mathematics and Its Applications", "Kenneth Rosen", "Data Structures and Algorithms",
     "Core mathematical foundations for computer science including logic, proofs, sets, relations, combinatorics, graph theory, and Boolean algebra.",
     "McGraw Hill", 2018, "978-1259676512", "", 3, "CSE-DSA-208", 0),
    ("Introduction to the Theory of Computation", "Michael Sipser", "Software Engineering",
     "Lucid exploration of finite automata, regular languages, context-free grammars, Turing machines, decidability, and complexity classes.",
     "Cengage Learning", 2012, "978-1133187790", "", 2, "CSE-SE-409", 0),

    # --- Web Development ---
    ("HTML and CSS", "Jon Duckett", "Web Development",
     "Visual beginner's guide to semantic HTML markup, page layout, typography, colors, forms, and responsive styling with CSS.",
     "Wiley", 2011, "978-1118008188", "", 4, "CSE-WEB-502", 0),
    ("JavaScript and JQuery", "Jon Duckett", "Web Development",
     "Clear visual walkthrough of client-side scripting, DOM events, form validation, asynchronous requests, and interactive UI patterns.",
     "Wiley", 2014, "978-1118531648", "", 2, "CSE-WEB-503", 0),
    ("Learning Web Design", "Jennifer Robbins", "Web Development",
     "Step-by-step primer covering how the web works, HTML5, CSS Flexbox and Grid, responsive images, accessibility, and introductory JavaScript.",
     "O'Reilly Media", 2018, "978-1491960202", "", 3, "CSE-WEB-504", 0),

    # --- Artificial Intelligence and Machine Learning ---
    ("Hands-On Machine Learning", "Aurélien Géron", "Artificial Intelligence and Machine Learning",
     "Practical guide to building intelligent systems using scikit-learn, Keras, and neural networks with end-to-end Python workflows.",
     "O'Reilly Media", 2022, "978-1098125974", "", 3, "CSE-AIML-601", 1),
    ("Artificial Intelligence: A Modern Approach", "Stuart Russell and Peter Norvig", "Artificial Intelligence and Machine Learning",
     "Standard university textbook covering search strategies, knowledge representation, probabilistic reasoning, machine learning, and NLP.",
     "Pearson", 2020, "978-0134610993", "", 2, "CSE-AIML-602", 0),

    # --- Interview and Placement Preparation ---
    ("Cracking the Coding Interview", "Gayle Laakmann McDowell", "Interview and Placement Preparation",
     "189 programming questions with detailed hints and optimal solutions covering arrays, trees, recursion, system design, and behavioral prep.",
     "CareerCup", 2015, "978-0984782857", "", 5, "CSE-PLC-701", 1),
    ("Elements of Programming Interviews", "Adnan Aziz", "Interview and Placement Preparation",
     "Focused collection of over 250 algorithmic interview problems with careful proofs, complexity analysis, and practical coding patterns.",
     "EPI Publishing", 2018, "978-1979973359", "", 2, "CSE-PLC-702", 0),
    ("Computer Science Distilled", "Wladston Ferreira Filho", "Interview and Placement Preparation",
     "Concise visual refresher of essential discrete math, data structures, algorithms, databases, and computer architecture for quick revision.",
     "Code Energy", 2017, "978-0997316025", "", 3, "CSE-PLC-703", 0),
    ("The Complete Software Developer's Career Guide", "John Sonmez", "Interview and Placement Preparation",
     "Practical advice on mastering technical interviews, building a portfolio, negotiating offers, learning new stacks, and growing as an engineer.",
     "Simple Programmer", 2017, "978-0999081419", "", 2, "CSE-PLC-704", 0),
]


def get_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(Config.DATABASE_PATH), exist_ok=True)
    conn = sqlite3.connect(Config.DATABASE_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def compute_availability_status(available_copies: int, total_copies: int, reserved_copies: int = 0, borrowed_copies: int = 0) -> str:
    if available_copies > 0:
        return "Available"
    if total_copies > 0 and (reserved_copies + borrowed_copies) > 0:
        return "Borrowed"
    return "Unavailable"


def get_library_settings(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM LibrarySettings WHERE setting_id = 1").fetchone()
    if row:
        return dict(row)
    return dict(Config.DEFAULT_LIBRARY_INFO)


def refresh_overdue_statuses(conn: sqlite3.Connection) -> int:
    """Automatically mark any Borrowed record past due_date as Overdue and log it."""
    today_iso = datetime.now().strftime("%Y-%m-%d")
    overdue_rows = conn.execute(
        """
        SELECT request_id, book_id, student_id, borrow_date, due_date
        FROM BorrowRequests
        WHERE status = 'Borrowed' AND due_date IS NOT NULL AND due_date < ?
        """,
        (today_iso,),
    ).fetchall()
    if not overdue_rows:
        return 0
    for row in overdue_rows:
        conn.execute(
            "UPDATE BorrowRequests SET status = 'Overdue' WHERE request_id = ?",
            (row["request_id"],),
        )
        conn.execute(
            """
            INSERT INTO BookTransactions (
                request_id, book_id, student_id, librarian_id, action_type,
                borrow_date, due_date, return_date, notes
            ) VALUES (?, ?, ?, NULL, 'Marked Overdue', ?, ?, NULL, ?)
            """,
            (
                row["request_id"],
                row["book_id"],
                row["student_id"],
                row["borrow_date"],
                row["due_date"],
                f"Automatically flagged overdue on {today_iso} (due {row['due_date']}).",
            ),
        )
    return len(overdue_rows)


def _needs_v2_migration(conn: sqlite3.Connection) -> bool:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    required = {"Students", "Books", "BorrowRequests", "Librarians", "BookTransactions", "LibrarySettings"}
    if not required.issubset(tables):
        return bool(tables - {"sqlite_sequence"})
    book_cols = {r[1] for r in conn.execute("PRAGMA table_info(Books)").fetchall()}
    if "available_copies" not in book_cols or "shelf_location" not in book_cols:
        return True
    return False


def _ensure_settings(conn: sqlite3.Connection) -> None:
    d = Config.DEFAULT_LIBRARY_INFO
    conn.execute(
        """
        INSERT OR IGNORE INTO LibrarySettings (
            setting_id, banner_text, opening_hours, counter_location,
            collection_instructions, return_instructions, contact_email, loan_duration_days
        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            d["banner_text"],
            d["opening_hours"],
            d["counter_location"],
            d["collection_instructions"],
            d["return_instructions"],
            d["contact_email"],
            d["loan_duration_days"],
        ),
    )


def init_database(reset: bool = False) -> None:
    if reset and os.path.exists(Config.DATABASE_PATH):
        os.remove(Config.DATABASE_PATH)

    if not reset and os.path.exists(Config.DATABASE_PATH):
        chk = get_connection()
        try:
            if _needs_v2_migration(chk):
                chk.close()
                os.remove(Config.DATABASE_PATH)
            else:
                chk.close()
        except sqlite3.Error:
            chk.close()
            os.remove(Config.DATABASE_PATH)

    conn = get_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        _ensure_settings(conn)

        book_count = conn.execute("SELECT COUNT(*) FROM Books").fetchone()[0]
        if book_count == 0:
            rows = [
                (
                    title, author, cat, desc, pub, year, isbn, cover,
                    total_copies, total_copies, 0, 0, shelf, "Available", featured,
                )
                for (title, author, cat, desc, pub, year, isbn, cover, total_copies, shelf, featured) in SEED_BOOKS
            ]
            conn.executemany(
                """
                INSERT INTO Books (
                    title, author, category, description, publisher,
                    publication_year, isbn, cover_image,
                    total_copies, available_copies, reserved_copies, borrowed_copies,
                    shelf_location, availability_status, is_featured
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

        # Optional initial librarian configured solely via environment variable
        env_lib_pw = os.environ.get("LIBRARIAN_INITIAL_PASSWORD") or os.environ.get("ADMIN_INITIAL_PASSWORD", "")
        env_lib_pw = env_lib_pw.strip()
        env_lib_email = (os.environ.get("LIBRARIAN_INITIAL_EMAIL") or os.environ.get("ADMIN_INITIAL_EMAIL", "librarian@bookbridge.edu")).strip().lower()
        if env_lib_pw and conn.execute("SELECT COUNT(*) FROM Librarians").fetchone()[0] == 0:
            conn.execute(
                "INSERT OR IGNORE INTO Librarians (full_name, email, staff_id, password_hash) VALUES (?, ?, ?, ?)",
                ("Head Librarian", env_lib_email, "LIB-01", _hash_password(env_lib_pw)),
            )

        # Seed sample students, active loan, overdue loan, and pending request (no hardcoded login passwords)
        if conn.execute("SELECT COUNT(*) FROM BorrowRequests").fetchone()[0] == 0:
            now = datetime.now()
            conn.execute(
                "INSERT OR IGNORE INTO Students (full_name, email, usn, department, semester, password_hash) VALUES (?, ?, ?, ?, ?, '!CLAIM_REQUIRED')",
                ("Ananya Rao", "ananya.rao@cse.edu", "1RV22CS014", "CSE", "4th Sem"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO Students (full_name, email, usn, department, semester, password_hash) VALUES (?, ?, ?, ?, ?, '!CLAIM_REQUIRED')",
                ("Karthik Menon", "karthik.menon@cse.edu", "1RV22CS048", "CSE", "6th Sem"),
            )
            u1 = conn.execute("SELECT student_id FROM Students WHERE email = ?", ("ananya.rao@cse.edu",)).fetchone()
            u2 = conn.execute("SELECT student_id FROM Students WHERE email = ?", ("karthik.menon@cse.edu",)).fetchone()
            b1 = conn.execute("SELECT book_id, total_copies FROM Books WHERE title = ?", ("Let Us C",)).fetchone()
            b2 = conn.execute("SELECT book_id, total_copies FROM Books WHERE title = ?", ("Grokking Algorithms",)).fetchone()
            b3 = conn.execute("SELECT book_id, total_copies FROM Books WHERE title = ?", ("Operating System Concepts",)).fetchone()

            # 1) Pending request (available_copies NOT decremented yet!)
            if u1 and b1:
                req_dt = (now - timedelta(days=1)).strftime("%Y-%m-%d")
                rid = conn.execute(
                    """
                    INSERT INTO BorrowRequests (
                        book_id, student_id, student_name, student_email, usn,
                        request_date, status, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?)
                    """,
                    (b1["book_id"], u1["student_id"], "Ananya Rao", "ananya.rao@cse.edu", "1RV22CS014", req_dt,
                     "Needed for C Programming lab preparation."),
                ).lastrowid
                conn.execute(
                    """
                    INSERT INTO BookTransactions (request_id, book_id, student_id, action_type, notes)
                    VALUES (?, ?, ?, 'Requested', ?)
                    """,
                    (rid, b1["book_id"], u1["student_id"], "Student submitted online borrow request."),
                )

            # 2) Currently Borrowed physical copy (1 copy checked out -> available reduced by 1)
            if u2 and b2:
                req_dt = (now - timedelta(days=5)).strftime("%Y-%m-%d")
                brw_dt = (now - timedelta(days=4)).strftime("%Y-%m-%d")
                due_dt = (now + timedelta(days=10)).strftime("%Y-%m-%d")
                rid = conn.execute(
                    """
                    INSERT INTO BorrowRequests (
                        book_id, student_id, student_name, student_email, usn,
                        request_date, approved_date, borrow_date, due_date, status, notes, librarian_notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Borrowed', ?, ?)
                    """,
                    (b2["book_id"], u2["student_id"], "Karthik Menon", "karthik.menon@cse.edu", "1RV22CS048",
                     req_dt, brw_dt, brw_dt, due_dt, "Exam revision.", "ID verified at Counter 2."),
                ).lastrowid
                new_avail = max(0, b2["total_copies"] - 1)
                status = compute_availability_status(new_avail, b2["total_copies"], 0, 1)
                conn.execute(
                    "UPDATE Books SET available_copies = ?, borrowed_copies = 1, availability_status = ? WHERE book_id = ?",
                    (new_avail, status, b2["book_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO BookTransactions (request_id, book_id, student_id, action_type, borrow_date, due_date, notes)
                    VALUES (?, ?, ?, 'Handed Over', ?, ?, ?)
                    """,
                    (rid, b2["book_id"], u2["student_id"], brw_dt, due_dt, "Physical copy handed over at library counter."),
                )

            # 3) One Overdue copy so librarian overdue tracking shows live data
            if u1 and b3:
                req_dt = (now - timedelta(days=21)).strftime("%Y-%m-%d")
                brw_dt = (now - timedelta(days=19)).strftime("%Y-%m-%d")
                due_dt = (now - timedelta(days=5)).strftime("%Y-%m-%d")
                rid = conn.execute(
                    """
                    INSERT INTO BorrowRequests (
                        book_id, student_id, student_name, student_email, usn,
                        request_date, approved_date, borrow_date, due_date, status, notes, librarian_notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Borrowed', ?, ?)
                    """,
                    (b3["book_id"], u1["student_id"], "Ananya Rao", "ananya.rao@cse.edu", "1RV22CS014",
                     req_dt, brw_dt, brw_dt, due_dt, "OS mid-semester prep.", "ID verified at Counter 2."),
                ).lastrowid
                new_avail = max(0, b3["total_copies"] - 1)
                status = compute_availability_status(new_avail, b3["total_copies"], 0, 1)
                conn.execute(
                    "UPDATE Books SET available_copies = ?, borrowed_copies = 1, availability_status = ? WHERE book_id = ?",
                    (new_avail, status, b3["book_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO BookTransactions (request_id, book_id, student_id, action_type, borrow_date, due_date, notes)
                    VALUES (?, ?, ?, 'Handed Over', ?, ?, ?)
                    """,
                    (rid, b3["book_id"], u1["student_id"], brw_dt, due_dt, "Physical copy handed over at library counter."),
                )
                refresh_overdue_statuses(conn)

        print(f"CSE College Library database ready at {Config.DATABASE_PATH}")
    finally:
        conn.close()


def create_librarian_interactive() -> None:
    init_database(reset=False)
    print("\n--- BookBridge Librarian Account Setup ---")
    full_name = input("Librarian full name: ").strip() or "Head Librarian"
    email = input("Librarian email: ").strip().lower()
    staff_id = input("Staff ID (e.g. LIB-01): ").strip().upper() or "LIB-01"
    password = getpass.getpass("Password (min 8 chars): ")

    if not email or "@" not in email:
        print("Error: Invalid email address.")
        sys.exit(1)
    if len(password) < 8:
        print("Error: Password must be at least 8 characters.")
        sys.exit(1)

    conn = get_connection()
    try:
        existing = conn.execute("SELECT librarian_id FROM Librarians WHERE email = ?", (email,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE Librarians SET full_name = ?, staff_id = ?, password_hash = ? WHERE librarian_id = ?",
                (full_name, staff_id, _hash_password(password), existing["librarian_id"]),
            )
            print(f"Updated librarian account '{email}'.")
        else:
            conn.execute(
                "INSERT INTO Librarians (full_name, email, staff_id, password_hash) VALUES (?, ?, ?, ?)",
                (full_name, email, staff_id, _hash_password(password)),
            )
            print(f"Created librarian account '{email}'.")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize the BookBridge CSE College Library SQLite database.")
    parser.add_argument("--reset", action="store_true", help="Rebuild database cleanly and re-seed books.")
    parser.add_argument("--create-librarian", "--create-admin", dest="create_librarian", action="store_true",
                        help="Create or update a librarian account.")
    args = parser.parse_args()
    if args.create_librarian:
        create_librarian_interactive()
    else:
        init_database(reset=args.reset)
