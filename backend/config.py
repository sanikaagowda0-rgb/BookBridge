import os
import secrets

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    DATABASE_PATH = os.path.join(BASE_DIR, "database", "library.db")
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB max upload
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
    LOAN_DURATION_DAYS = 14

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") == "production"

    CATEGORIES = [
        "C Programming",
        "Python Programming",
        "Java Programming",
        "Data Structures and Algorithms",
        "Database Management Systems",
        "Operating Systems",
        "Computer Networks",
        "Computer Organization and Architecture",
        "Software Engineering",
        "Web Development",
        "Artificial Intelligence and Machine Learning",
        "Interview and Placement Preparation",
    ]

    BORROW_STATUSES = (
        "Pending",
        "Approved",
        "Rejected",
        "Borrowed",
        "Returned",
        "Overdue",
    )

    DEFAULT_LIBRARY_INFO = {
        "banner_text": (
            "BookBridge is connected to the college library. Students can reserve books "
            "online and collect them physically from the designated library counter after approval."
        ),
        "opening_hours": "Mon – Fri: 09:00 – 17:30 | Sat: 09:30 – 14:00 | Sun: Closed",
        "counter_location": "CSE Department Library, Ground Floor — Issue & Return Counter 2",
        "collection_instructions": (
            "Wait until your request status changes to Approved in your Student Dashboard. "
            "Visit the designated library counter with your valid College ID card and request ID. "
            "The librarian will verify your identity and hand over the physical copy."
        ),
        "return_instructions": (
            "Bring the borrowed book back directly to the library counter on or before the due date. "
            "Wait for the librarian to inspect the copy and mark it Returned so your account and "
            "available inventory update immediately."
        ),
        "contact_email": "cse-library@bookbridge.edu",
        "loan_duration_days": 14,
    }
