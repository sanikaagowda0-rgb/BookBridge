import os
import secrets

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    DATABASE_PATH = os.path.abspath(
        os.environ.get("DATABASE_PATH", "").strip()
        or os.path.join(BASE_DIR, "database", "library.db")
    )
    UPLOAD_FOLDER = os.path.abspath(
        os.environ.get("UPLOAD_FOLDER", "").strip()
        or os.path.join(BASE_DIR, "uploads")
    )
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB max upload
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

    # Borrowing durations and extension rules
    LOAN_DURATION_DAYS = 14
    ALLOWED_DURATIONS = (7, 14, 21, 30)
    EXTENSION_DAY_OPTIONS = (2, 3, 5, 7, 10, 14)
    MAX_EXTENSION_DAYS = 30

    # Cambridge Institute of Technology restriction & pickup info
    ALLOWED_STUDENT_DOMAIN = "@cambridge.edu.in"
    ACCESS_RESTRICTED_TITLE = "ACCESS RESTRICTED!"
    ACCESS_RESTRICTED_MESSAGE = (
        "Sorry! BookBridge is exclusively available to students of Cambridge Institute "
        "of Technology. Please register using your official college email address."
    )
    SINGLE_LIBRARIAN_MESSAGE = (
        "LIBRARIAN ACCOUNT ALREADY EXISTS. Please contact the existing librarian for access."
    )
    COLLECTION_LOCATION = (
        "Cambridge Institute of Technology,\n"
        "K. R. Puram, Bengaluru, Karnataka."
    )
    COLLECTION_LOCATION_LINE = "Cambridge Institute of Technology, K. R. Puram, Bengaluru, Karnataka."
    COLLECTION_TIMINGS = "Monday to Friday\n9:00 AM – 5:00 PM."
    COLLECTION_TIMINGS_LINE = "Monday to Friday, 9:00 AM – 5:00 PM."

    # Reminder scheduler interval (seconds)
    REMINDER_CHECK_INTERVAL_SECONDS = 3600

    # Optional base URL for outbound email references (falls back to platform APP_URL when APP_BASE_URL is unset)
    APP_BASE_URL = (os.environ.get("APP_BASE_URL") or os.environ.get("APP_URL") or "").strip().rstrip("/")

    # SMTP configuration (exclusively from environment variables; never hardcoded)
    SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_FROM_EMAIL = os.environ.get("SMTP_FROM_EMAIL", "").strip()
    SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "1").strip().lower() not in ("0", "false", "no")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    _secure_env = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower()
    if _secure_env in ("1", "true", "yes"):
        SESSION_COOKIE_SECURE = True
    elif _secure_env in ("0", "false", "no"):
        SESSION_COOKIE_SECURE = False
    else:
        SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") == "production" or bool(os.environ.get("RENDER"))

    # Exclusive Computer Science and Engineering categories
    CATEGORIES = [
        "Programming Languages",
        "Data Structures and Algorithms",
        "Database Management Systems",
        "Operating Systems",
        "Computer Networks",
        "Software Engineering",
        "Web Development",
        "Artificial Intelligence",
        "Machine Learning",
        "Computer Organization and Architecture",
        "Cybersecurity",
        "Cloud Computing",
        "Computer Science Mathematics",
    ]

    BOOK_CONDITIONS = ("Like New", "Good", "Acceptable")
    AVAILABILITY_STATUSES = ("Available", "Partially Available", "Borrowed", "Unavailable")
    BORROW_STATUSES = ("Pending", "Approved", "Issued", "Returned", "Rejected")
    ACTIVE_BORROW_STATUSES = ("Pending", "Approved", "Issued", "Borrowed")
    EXCHANGE_STATUSES = ("Pending", "Accepted", "Rejected", "Completed")
    EXTENSION_STATUSES = ("Pending", "Approved", "Rejected")
    LOST_REPORT_STATUSES = ("Submitted", "Under Review", "Action Required", "Resolved")
    USER_ROLES = ("user", "admin")
