"""SQLite database schema, non-destructive CSE migration, and catalog seeding.

Preserves all existing user accounts, legacy tables, and borrowing history while
focusing the active BookBridge catalogue and community exchange exclusively on
Computer Science and Engineering (CSE) textbooks.

Active tables:
    - Users (user_id, full_name, email, username, phone, password_hash, role, created_at)
    - Books (supports Available, Partially Available, Borrowed, Unavailable)
    - Borrowings (supports Pending, Approved, Issued, Returned, Rejected)
    - Exchange_Listings (CSE textbooks only)
    - Exchange_Requests (dual-confirmation peer exchange workflow)
    - Contact_Messages

Archived (non-destructive) tables created when migrating out general reading items:
    - Legacy_Books_Archive
    - Legacy_Exchange_Archive

Usage:
    python -m backend.database                  # Migrate non-destructively & seed CSE catalog
    python -m backend.database --create-admin   # Create or promote a librarian/admin account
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

CREATE TABLE IF NOT EXISTS Users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    username TEXT UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '!CLAIM_REQUIRED',
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS Books (
    book_id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    publisher TEXT DEFAULT '',
    publication_year INTEGER,
    isbn TEXT,
    cover_image TEXT DEFAULT '',
    total_copies INTEGER NOT NULL DEFAULT 1 CHECK (total_copies >= 0),
    available_copies INTEGER NOT NULL DEFAULT 1 CHECK (available_copies >= 0),
    reserved_copies INTEGER NOT NULL DEFAULT 0 CHECK (reserved_copies >= 0),
    borrowed_copies INTEGER NOT NULL DEFAULT 0 CHECK (borrowed_copies >= 0),
    shelf_location TEXT NOT NULL DEFAULT 'CSE-01',
    availability_status TEXT NOT NULL DEFAULT 'Available'
        CHECK (availability_status IN ('Available', 'Partially Available', 'Borrowed', 'Unavailable')),
    is_featured INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS Borrowings (
    borrowing_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    request_date TEXT NOT NULL,
    borrow_date TEXT,
    due_date TEXT,
    return_date TEXT,
    status TEXT NOT NULL DEFAULT 'Pending'
        CHECK (status IN ('Pending', 'Approved', 'Issued', 'Borrowed', 'Returned', 'Rejected')),
    notes TEXT DEFAULT '',
    admin_notes TEXT DEFAULT '',
    FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (book_id) REFERENCES Books(book_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS Exchange_Listings (
    listing_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    condition TEXT NOT NULL CHECK (condition IN ('Like New', 'Good', 'Acceptable')),
    preferred_exchange TEXT DEFAULT '',
    image TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Available'
        CHECK (status IN ('Available', 'Pending', 'Exchanged', 'Removed')),
    is_reported INTEGER NOT NULL DEFAULT 0,
    report_reason TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS Exchange_Requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    requester_id INTEGER NOT NULL,
    offered_book_id INTEGER,
    message TEXT DEFAULT '',
    request_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending'
        CHECK (status IN ('Pending', 'Accepted', 'Rejected', 'Completed')),
    owner_confirmed INTEGER NOT NULL DEFAULT 0,
    requester_confirmed INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (listing_id) REFERENCES Exchange_Listings(listing_id) ON DELETE CASCADE,
    FOREIGN KEY (requester_id) REFERENCES Users(user_id) ON DELETE CASCADE,
    FOREIGN KEY (offered_book_id) REFERENCES Exchange_Listings(listing_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS Contact_Messages (
    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    subject TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_books_cat ON Books(category);
CREATE INDEX IF NOT EXISTS idx_books_avail ON Books(availability_status);
CREATE INDEX IF NOT EXISTS idx_borrowings_user ON Borrowings(user_id);
CREATE INDEX IF NOT EXISTS idx_borrowings_book ON Borrowings(book_id);
CREATE INDEX IF NOT EXISTS idx_borrowings_status ON Borrowings(status);
CREATE INDEX IF NOT EXISTS idx_listings_user ON Exchange_Listings(user_id);
CREATE INDEX IF NOT EXISTS idx_listings_status ON Exchange_Listings(status);
CREATE INDEX IF NOT EXISTS idx_exreq_listing ON Exchange_Requests(listing_id);
CREATE INDEX IF NOT EXISTS idx_exreq_requester ON Exchange_Requests(requester_id);
"""

# General reading titles to archive out of the exclusive CSE catalogue (never destroyed)
NON_CSE_CATEGORIES = {
    "Biography", "Self-Help", "Fiction", "Business",
    "Science", "History", "Literature", "Mystery", "Education",
}

LEGACY_TO_CSE_CATEGORY = {
    "C Programming": "Programming Languages",
    "Python Programming": "Programming Languages",
    "Java Programming": "Programming Languages",
    "Data Structures and Algorithms": "Data Structures and Algorithms",
    "Database Management Systems": "Database Management Systems",
    "Operating Systems": "Operating Systems",
    "Computer Networks": "Computer Networks",
    "Computer Organization and Architecture": "Computer Organization and Architecture",
    "Software Engineering": "Software Engineering",
    "Web Development": "Web Development",
    "Artificial Intelligence and Machine Learning": "Artificial Intelligence",
    "Interview and Placement Preparation": "Data Structures and Algorithms",
}

# Title-specific overrides for accurate CSE categorization
TITLE_CATEGORY_OVERRIDES = {
    "hands-on machine learning": "Machine Learning",
    "artificial intelligence: a modern approach": "Artificial Intelligence",
    "discrete mathematics and its applications": "Computer Science Mathematics",
    "introduction to the theory of computation": "Computer Science Mathematics",
    "computer science distilled": "Computer Science Mathematics",
    "the complete software developer's career guide": "Software Engineering",
    "eloquent javascript": "Web Development",
}

# 8 featured core CSE textbooks for the homepage
FEATURED_CSE_TITLES = {
    "let us c",
    "introduction to algorithms",
    "operating system concepts",
    "database system concepts",
    "computer networking: a top-down approach",
    "software engineering",
    "artificial intelligence: a modern approach",
    "computer organization and design",
}

# Additional CSE textbooks to add without inventing ISBNs or publication details
ADDITIONAL_CSE_BOOKS = [
    ("Programming in ANSI C", "E. Balagurusamy", "Programming Languages",
     "A widely adopted undergraduate textbook covering ANSI C fundamentals, control structures, arrays, pointers, structures, and file handling with clear examples and exercises.",
     "", 4, 0),
    ("Computer Networking: A Top-Down Approach", "James Kurose and Keith Ross", "Computer Networks",
     "A comprehensive computer networking textbook examining application, transport, network, and link layers with protocol walkthroughs and practical lab perspectives.",
     "static/images/cover_networks_sky.jpg", 4, 1),
    ("Cryptography and Network Security", "William Stallings", "Cybersecurity",
     "Core textbook covering symmetric and public-key cryptography, cryptographic hash functions, authentication, TLS, and network security principles for CSE students.",
     "", 3, 0),
    ("Computer Security: Principles and Practice", "William Stallings and Lawrie Brown", "Cybersecurity",
     "Structured guide to system security, access control, malware defenses, software vulnerabilities, and security management practices.",
     "", 3, 0),
    ("Hacking: The Art of Exploitation", "Jon Erickson", "Cybersecurity",
     "Hands-on technical exploration of low-level programming, memory errors, shellcode, and network exploitation techniques from a security engineering perspective.",
     "", 2, 0),
    ("Cloud Computing: Concepts, Technology & Architecture", "Thomas Erl", "Cloud Computing",
     "Foundational introduction to cloud service models, virtualization, multi-tenancy, distributed scalability, and cloud architecture patterns.",
     "", 3, 0),
    ("Designing Data-Intensive Applications", "Martin Kleppmann", "Cloud Computing",
     "In-depth technical study of reliability, replication, partitioning, consensus, and distributed data systems used in modern cloud platforms.",
     "", 3, 0),
    ("Building Microservices", "Sam Newman", "Cloud Computing",
     "Practical architectural guide to decomposing systems, inter-service communication, deployment pipelines, and cloud-native operational resilience.",
     "", 2, 0),
    ("Concrete Mathematics", "Ronald Graham, Donald Knuth, and Oren Patashnik", "Computer Science Mathematics",
     "Classic foundation for computer science combining continuous and discrete mathematics: recurrences, sums, number theory, and generating functions.",
     "", 2, 0),
    ("Deep Learning", "Ian Goodfellow, Yoshua Bengio, and Aaron Courville", "Machine Learning",
     "Rigorous reference covering linear algebra, probability, feedforward networks, convolutional models, sequence modeling, and optimization.",
     "", 3, 0),
    ("Pattern Recognition and Machine Learning", "Christopher M. Bishop", "Machine Learning",
     "Graduate-level textbook developing probabilistic foundations for regression, classification, neural networks, kernel methods, and graphical models.",
     "", 2, 0),
    ("Artificial Intelligence: A Guide to Intelligent Systems", "Michael Negnevitsky", "Artificial Intelligence",
     "Accessible textbook introducing rule-based expert systems, fuzzy logic, neural networks, evolutionary computation, and hybrid intelligent systems.",
     "", 2, 0),
    ("Clean Code", "Robert C. Martin", "Software Engineering",
     "Practical guide to writing readable, maintainable, well-tested software through disciplined naming, small functions, and thoughtful refactoring.",
     "", 3, 0),
    ("Modern Operating Systems", "Andrew S. Tanenbaum", "Operating Systems",
     "Detailed examination of processes, threads, memory management, file systems, I/O, virtualization, and distributed operating systems.",
     "", 3, 0),
]


def get_connection() -> sqlite3.Connection:
    db_path = os.path.abspath(Config.DATABASE_PATH)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
    except sqlite3.OperationalError:
        pass
    return conn


def compute_availability_status(available_copies: int, total_copies: int, reserved_copies: int = 0, borrowed_copies: int = 0) -> str:
    """Compute exact physical availability status from live copy counts."""
    avail = int(available_copies)
    total = int(total_copies)
    active = int(reserved_copies) + int(borrowed_copies)
    if total <= 0:
        return "Unavailable"
    if avail >= total:
        return "Available"
    if avail > 0:
        return "Partially Available"
    if active > 0:
        return "Borrowed"
    return "Unavailable"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _table_cols(conn: sqlite3.Connection, name: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def _ensure_users_username_column(conn: sqlite3.Connection) -> None:
    if _table_exists(conn, "Users"):
        cols = _table_cols(conn, "Users")
        if "username" not in cols:
            conn.execute("ALTER TABLE Users ADD COLUMN username TEXT COLLATE NOCASE")
        # Legacy column kept harmlessly on existing DBs so zero historical records are dropped;
        # clear any leftover pending verification tokens safely.
        if "verification_token_hash" in cols:
            conn.execute("UPDATE Users SET verification_token_hash = NULL, verification_expires_at = NULL WHERE verification_token_hash IS NOT NULL OR verification_expires_at IS NOT NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON Users(username) WHERE username IS NOT NULL AND username != ''"
        )
        # Strictly enforce at most ONE librarian account at the database layer
        admin_count = conn.execute("SELECT COUNT(*) FROM Users WHERE role = 'admin'").fetchone()[0]
        if admin_count <= 1:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_single_admin ON Users(role) WHERE role = 'admin'"
            )


def _ensure_enhancement_schema(conn: sqlite3.Connection) -> None:
    """Safely add borrowing duration columns and new enhancement tables without losing any existing records."""
    if _table_exists(conn, "Borrowings"):
        bcols = _table_cols(conn, "Borrowings")
        if "requested_duration_days" not in bcols:
            conn.execute("ALTER TABLE Borrowings ADD COLUMN requested_duration_days INTEGER NOT NULL DEFAULT 14")
        if "approved_duration_days" not in bcols:
            conn.execute("ALTER TABLE Borrowings ADD COLUMN approved_duration_days INTEGER")
        if "approved_date" not in bcols:
            conn.execute("ALTER TABLE Borrowings ADD COLUMN approved_date TEXT")
        # Backfill approved_duration_days for already-issued rows that have borrow_date + due_date
        conn.execute(
            """
            UPDATE Borrowings
            SET approved_duration_days = COALESCE(approved_duration_days, requested_duration_days, 14)
            WHERE status IN ('Approved', 'Issued', 'Borrowed', 'Returned') AND approved_duration_days IS NULL
            """
        )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS Extension_Requests (
            extension_id INTEGER PRIMARY KEY AUTOINCREMENT,
            borrowing_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            original_due_date TEXT NOT NULL,
            requested_days INTEGER NOT NULL CHECK (requested_days >= 1 AND requested_days <= 30),
            requested_due_date TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Approved', 'Rejected')),
            librarian_notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            reviewed_at TEXT,
            FOREIGN KEY (borrowing_id) REFERENCES Borrowings(borrowing_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_ext_single_pending
            ON Extension_Requests(borrowing_id) WHERE status = 'Pending';
        CREATE INDEX IF NOT EXISTS idx_ext_user ON Extension_Requests(user_id);
        CREATE INDEX IF NOT EXISTS idx_ext_status ON Extension_Requests(status);

        CREATE TABLE IF NOT EXISTS Notifications (
            notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            borrowing_id INTEGER,
            notif_type TEXT NOT NULL,
            due_date_snapshot TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (borrowing_id) REFERENCES Borrowings(borrowing_id) ON DELETE CASCADE
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_notif_unique_reminder
            ON Notifications(user_id, COALESCE(borrowing_id, 0), notif_type, due_date_snapshot)
            WHERE notif_type IN ('reminder_3d', 'reminder_2d', 'reminder_0d', 'overdue');
        CREATE INDEX IF NOT EXISTS idx_notif_user ON Notifications(user_id);
        CREATE INDEX IF NOT EXISTS idx_notif_read ON Notifications(is_read);

        CREATE TABLE IF NOT EXISTS Lost_Book_Reports (
            report_id INTEGER PRIMARY KEY AUTOINCREMENT,
            borrowing_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Submitted'
                CHECK (status IN ('Submitted', 'Under Review', 'Action Required', 'Resolved')),
            librarian_response TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (borrowing_id) REFERENCES Borrowings(borrowing_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (book_id) REFERENCES Books(book_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_lost_user ON Lost_Book_Reports(user_id);
        CREATE INDEX IF NOT EXISTS idx_lost_status ON Lost_Book_Reports(status);

        CREATE TABLE IF NOT EXISTS Email_Log (
            email_id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            email_type TEXT NOT NULL,
            status TEXT NOT NULL,
            detail TEXT DEFAULT '',
            borrowing_id INTEGER,
            dedup_key TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (borrowing_id) REFERENCES Borrowings(borrowing_id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_email_log_type ON Email_Log(email_type);
        """
    )
    ecols = _table_cols(conn, "Email_Log")
    if "dedup_key" not in ecols:
        conn.execute("ALTER TABLE Email_Log ADD COLUMN dedup_key TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_email_log_dedup ON Email_Log(dedup_key) WHERE dedup_key IS NOT NULL AND status = 'sent'"
    )


def _rebuild_books_table_if_needed(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='Books'"
    ).fetchone()
    if row and "Partially Available" in (row[0] or ""):
        return

    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE Books_new (
                book_id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                publisher TEXT DEFAULT '',
                publication_year INTEGER,
                isbn TEXT,
                cover_image TEXT DEFAULT '',
                total_copies INTEGER NOT NULL DEFAULT 1 CHECK (total_copies >= 0),
                available_copies INTEGER NOT NULL DEFAULT 1 CHECK (available_copies >= 0),
                reserved_copies INTEGER NOT NULL DEFAULT 0 CHECK (reserved_copies >= 0),
                borrowed_copies INTEGER NOT NULL DEFAULT 0 CHECK (borrowed_copies >= 0),
                shelf_location TEXT NOT NULL DEFAULT 'CSE-01',
                availability_status TEXT NOT NULL DEFAULT 'Available'
                    CHECK (availability_status IN ('Available', 'Partially Available', 'Borrowed', 'Unavailable')),
                is_featured INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        cols = _table_cols(conn, "Books")
        copy_cols = [
            "book_id", "title", "author", "category", "description", "publisher",
            "publication_year", "isbn", "cover_image", "total_copies", "available_copies",
            "reserved_copies", "borrowed_copies", "shelf_location", "availability_status",
            "is_featured", "created_at",
        ]
        present = [c for c in copy_cols if c in cols]
        col_list = ", ".join(present)
        conn.execute(f"INSERT INTO Books_new ({col_list}) SELECT {col_list} FROM Books")
        conn.execute("DROP TABLE Books")
        conn.execute("ALTER TABLE Books_new RENAME TO Books")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_cat ON Books(category)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_books_avail ON Books(availability_status)")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _rebuild_borrowings_table_if_needed(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='Borrowings'"
    ).fetchone()
    if row and "'Issued'" in (row[0] or ""):
        conn.execute("UPDATE Borrowings SET status = 'Issued' WHERE status = 'Borrowed'")
        return

    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE Borrowings_new (
                borrowing_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                book_id INTEGER NOT NULL,
                request_date TEXT NOT NULL,
                borrow_date TEXT,
                due_date TEXT,
                return_date TEXT,
                status TEXT NOT NULL DEFAULT 'Pending'
                    CHECK (status IN ('Pending', 'Approved', 'Issued', 'Borrowed', 'Returned', 'Rejected')),
                notes TEXT DEFAULT '',
                admin_notes TEXT DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (book_id) REFERENCES Books(book_id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            INSERT INTO Borrowings_new (
                borrowing_id, user_id, book_id, request_date, borrow_date,
                due_date, return_date, status, notes, admin_notes
            )
            SELECT borrowing_id, user_id, book_id, request_date, borrow_date,
                   due_date, return_date,
                   CASE WHEN status = 'Borrowed' THEN 'Issued' ELSE status END,
                   notes, admin_notes
            FROM Borrowings
            """
        )
        conn.execute("DROP TABLE Borrowings")
        conn.execute("ALTER TABLE Borrowings_new RENAME TO Borrowings")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_borrowings_user ON Borrowings(user_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_borrowings_book ON Borrowings(book_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_borrowings_status ON Borrowings(status)")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_to_cse_catalog(conn: sqlite3.Connection) -> None:
    """Archive non-CSE general books, normalize categories to 13 CSE genres, and seed missing textbooks."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS Legacy_Books_Archive (
            book_id INTEGER PRIMARY KEY,
            title TEXT,
            author TEXT,
            category TEXT,
            description TEXT,
            publisher TEXT,
            publication_year INTEGER,
            isbn TEXT,
            cover_image TEXT,
            total_copies INTEGER,
            available_copies INTEGER,
            archived_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )

    # Archive & remove non-CSE general reading books (only if they have zero active borrowings)
    placeholders = ",".join("?" for _ in NON_CSE_CATEGORIES)
    non_cse_rows = conn.execute(
        f"SELECT * FROM Books WHERE category IN ({placeholders})",
        tuple(NON_CSE_CATEGORIES),
    ).fetchall()
    for row in non_cse_rows:
        has_loan = conn.execute(
            "SELECT 1 FROM Borrowings WHERE book_id = ? LIMIT 1", (row["book_id"],)
        ).fetchone()
        if not has_loan:
            conn.execute(
                """
                INSERT OR IGNORE INTO Legacy_Books_Archive (
                    book_id, title, author, category, description, publisher,
                    publication_year, isbn, cover_image, total_copies, available_copies
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["book_id"], row["title"], row["author"], row["category"],
                    row["description"], row["publisher"], row["publication_year"],
                    row["isbn"], row["cover_image"], row["total_copies"], row["available_copies"],
                ),
            )
            conn.execute("DELETE FROM Books WHERE book_id = ?", (row["book_id"],))

    # Re-categorize remaining CSE books cleanly into the 13 CSE categories
    existing_books = conn.execute("SELECT book_id, title, category FROM Books").fetchall()
    for bk in existing_books:
        t_low = (bk["title"] or "").strip().lower()
        new_cat = TITLE_CATEGORY_OVERRIDES.get(t_low) or LEGACY_TO_CSE_CATEGORY.get(bk["category"], bk["category"])
        if new_cat != bk["category"] and new_cat in Config.CATEGORIES:
            conn.execute("UPDATE Books SET category = ? WHERE book_id = ?", (new_cat, bk["book_id"]))

    # Seed additional CSE textbooks (no invented ISBNs, publishers, or years)
    for (title, author, cat, desc, cover, copies, _feat) in ADDITIONAL_CSE_BOOKS:
        found = conn.execute("SELECT book_id, cover_image FROM Books WHERE LOWER(title) = LOWER(?)", (title,)).fetchone()
        if found:
            if cover and not found["cover_image"]:
                conn.execute("UPDATE Books SET cover_image = ? WHERE book_id = ?", (cover, found["book_id"]))
        else:
            conn.execute(
                """
                INSERT INTO Books (
                    title, author, category, description, publisher, publication_year, isbn,
                    cover_image, total_copies, available_copies, reserved_copies, borrowed_copies,
                    shelf_location, availability_status, is_featured
                ) VALUES (?, ?, ?, ?, '', NULL, NULL, ?, ?, ?, 0, 0, ?, 'Available', 0)
                """,
                (title, author, cat, desc, cover, copies, copies, f"CSE-{cat[:3].upper()}"),
            )

    # Set clean featured flags for the 8 core CSE textbooks
    conn.execute("UPDATE Books SET is_featured = 0")
    for title in FEATURED_CSE_TITLES:
        conn.execute("UPDATE Books SET is_featured = 1 WHERE LOWER(title) = ?", (title,))

    # Recompute exact availability_status for every book from real copy counts
    for bk in conn.execute(
        "SELECT book_id, available_copies, total_copies, reserved_copies, borrowed_copies FROM Books"
    ).fetchall():
        st = compute_availability_status(
            bk["available_copies"], bk["total_copies"], bk["reserved_copies"], bk["borrowed_copies"]
        )
        conn.execute("UPDATE Books SET availability_status = ? WHERE book_id = ?", (st, bk["book_id"]))


def _migrate_cse_exchange_listings(conn: sqlite3.Connection) -> None:
    """Archive non-CSE sample exchange listings and ensure CSE student exchange samples exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS Legacy_Exchange_Archive (
            listing_id INTEGER PRIMARY KEY,
            user_id INTEGER,
            title TEXT,
            author TEXT,
            category TEXT,
            description TEXT,
            condition TEXT,
            status TEXT,
            archived_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )

    # Ensure two sample reader profiles exist (no hardcoded passwords)
    conn.execute(
        "INSERT OR IGNORE INTO Users (full_name, email, phone, password_hash, role) VALUES (?, ?, '', '!CLAIM_REQUIRED', 'user')",
        ("Ananya Rao", "ananya.rao@cse.edu"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO Users (full_name, email, phone, password_hash, role) VALUES (?, ?, '', '!CLAIM_REQUIRED', 'user')",
        ("Karthik Menon", "karthik.menon@cse.edu"),
    )

    placeholders = ",".join("?" for _ in NON_CSE_CATEGORIES)
    old_ex = conn.execute(
        f"SELECT * FROM Exchange_Listings WHERE category IN ({placeholders})",
        tuple(NON_CSE_CATEGORIES),
    ).fetchall()
    if old_ex:
        for row in old_ex:
            conn.execute(
                """
                INSERT OR IGNORE INTO Legacy_Exchange_Archive (
                    listing_id, user_id, title, author, category, description, condition, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row["listing_id"], row["user_id"], row["title"], row["author"], row["category"],
                 row["description"], row["condition"], row["status"]),
            )
            conn.execute("DELETE FROM Exchange_Listings WHERE listing_id = ?", (row["listing_id"],))

    # Re-categorize any remaining legacy CSE exchange categories
    for row in conn.execute("SELECT listing_id, category FROM Exchange_Listings").fetchall():
        mapped = LEGACY_TO_CSE_CATEGORY.get(row["category"])
        if mapped:
            conn.execute("UPDATE Exchange_Listings SET category = ? WHERE listing_id = ?", (mapped, row["listing_id"]))

    if conn.execute("SELECT COUNT(*) FROM Exchange_Listings").fetchone()[0] == 0:
        u1 = conn.execute("SELECT user_id FROM Users WHERE LOWER(email) = ?", ("ananya.rao@cse.edu",)).fetchone()
        u2 = conn.execute("SELECT user_id FROM Users WHERE LOWER(email) = ?", ("karthik.menon@cse.edu",)).fetchone()
        if u1 and u2:
            today = datetime.now()
            samples = [
                (u1["user_id"], "Clean Code", "Robert C. Martin", "Software Engineering",
                 "Clean paperback copy with light pencil notes in chapter three. Great for software design labs.",
                 "Good", "Design Patterns or Refactoring", "", "Available"),
                (u2["user_id"], "Python Crash Course", "Eric Matthes", "Programming Languages",
                 "Excellent condition, read once for introductory Python coursework.",
                 "Like New", "Automate the Boring Stuff with Python", "static/images/cover_python_blue.jpg", "Available"),
                (u1["user_id"], "Data Structures Using C", "Reema Thareja", "Data Structures and Algorithms",
                 "Well-maintained textbook covering stacks, queues, trees, and graphs with C implementations.",
                 "Good", "Grokking Algorithms", "", "Available"),
                (u2["user_id"], "Computer Networks", "Andrew S. Tanenbaum", "Computer Networks",
                 "Minor corner wear from carrying in a backpack, all pages crisp and unmarked.",
                 "Acceptable", "Cryptography and Network Security", "static/images/cover_networks_sky.jpg", "Available"),
                (u1["user_id"], "Let Us C", "Yashavant Kanetkar", "Programming Languages",
                 "Exchanged with a classmate after first-semester C programming.",
                 "Good", "Head First Java", "", "Exchanged"),
                (u2["user_id"], "Head First Java", "Kathy Sierra and Bert Bates", "Programming Languages",
                 "Exchanged through BookBridge CSE peer book sharing.",
                 "Good", "Let Us C", "", "Exchanged"),
            ]
            ids = []
            for row in samples:
                ids.append(
                    conn.execute(
                        """
                        INSERT INTO Exchange_Listings (
                            user_id, title, author, category, description,
                            condition, preferred_exchange, image, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        row,
                    ).lastrowid
                )
            conn.execute(
                """
                INSERT INTO Exchange_Requests (
                    listing_id, requester_id, offered_book_id, message,
                    request_date, status, owner_confirmed, requester_confirmed
                ) VALUES (?, ?, ?, ?, ?, 'Completed', 1, 1)
                """,
                (
                    ids[4], u2["user_id"], ids[5],
                    "Would love to swap Head First Java for Let Us C!",
                    (today - timedelta(days=9)).strftime("%Y-%m-%d"),
                ),
            )


def init_database() -> None:
    """Create missing tables, upgrade schema non-destructively, and enforce CSE-only default catalogue."""
    conn = get_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        _ensure_users_username_column(conn)
        _rebuild_books_table_if_needed(conn)
        _rebuild_borrowings_table_if_needed(conn)
        _ensure_enhancement_schema(conn)
        _migrate_to_cse_catalog(conn)
        _migrate_cse_exchange_listings(conn)

        # Optional initial librarian configured solely via environment variables
        env_admin_pw = os.environ.get("ADMIN_INITIAL_PASSWORD", "").strip()
        env_admin_email = os.environ.get("ADMIN_INITIAL_EMAIL", "librarian@bookbridge.edu").strip().lower()
        env_admin_user = os.environ.get("ADMIN_INITIAL_USERNAME", "librarian").strip().lower()
        if env_admin_pw and conn.execute("SELECT COUNT(*) FROM Users WHERE role = 'admin'").fetchone()[0] == 0:
            conn.execute(
                "INSERT OR IGNORE INTO Users (full_name, email, username, phone, password_hash, role) VALUES (?, ?, ?, '', ?, 'admin')",
                ("BookBridge Librarian", env_admin_email, env_admin_user, _hash_password(env_admin_pw)),
            )

        print(f"BookBridge CSE database ready at {Config.DATABASE_PATH}")
    finally:
        conn.close()


def create_admin_interactive() -> None:
    init_database()
    print("\n--- BookBridge Librarian Account Setup ---")
    full_name = input("Librarian full name: ").strip() or "BookBridge Librarian"
    email = input("Librarian email: ").strip().lower()
    username = input("Username (optional, e.g. librarian): ").strip().lower() or None
    phone = input("Phone (optional): ").strip()
    password = getpass.getpass("Password (min 8 chars): ")

    if not email or "@" not in email:
        print("Error: Invalid email address.")
        sys.exit(1)
    if len(password) < 8:
        print("Error: Password must be at least 8 characters.")
        sys.exit(1)

    conn = get_connection()
    try:
        existing_admin = conn.execute("SELECT user_id, email FROM Users WHERE role = 'admin' LIMIT 1").fetchone()
        if existing_admin and existing_admin["email"].lower() != email:
            print(Config.SINGLE_LIBRARIAN_MESSAGE)
            print(f"Existing librarian account email: {existing_admin['email']}")
            sys.exit(1)
        existing = conn.execute("SELECT user_id FROM Users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE Users SET full_name=?, username=?, phone=?, password_hash=?, role='admin' WHERE user_id=?",
                (full_name, username, phone, _hash_password(password), existing["user_id"]),
            )
            print(f"Updated existing librarian account '{email}'.")
        else:
            conn.execute(
                "INSERT INTO Users (full_name, email, username, phone, password_hash, role) VALUES (?, ?, ?, ?, ?, 'admin')",
                (full_name, email, username, phone, _hash_password(password)),
            )
            print(f"Created librarian account '{email}'.")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migrate and seed the BookBridge CSE SQLite database non-destructively.")
    parser.add_argument("--create-admin", action="store_true", help="Create or update a librarian account.")
    args = parser.parse_args()
    if args.create_admin:
        create_admin_interactive()
    else:
        init_database()
