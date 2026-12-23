"""Secure SMTP email service for BookBridge approvals, return reminders, and librarian responses.

Reads SMTP credentials exclusively from environment variables:
    SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM_EMAIL, SMTP_USE_TLS

Logs delivery attempts in the Email_Log SQLite table without storing passwords or secrets.
"""

import os
import smtplib
import sqlite3
from email.message import EmailMessage
from typing import Optional

from backend.config import Config


def _smtp_settings() -> dict:
    host = os.environ.get("SMTP_HOST", Config.SMTP_HOST).strip()
    port_raw = os.environ.get("SMTP_PORT", str(Config.SMTP_PORT)).strip()
    username = os.environ.get("SMTP_USERNAME", Config.SMTP_USERNAME).strip()
    password = os.environ.get("SMTP_PASSWORD", Config.SMTP_PASSWORD)
    from_email = os.environ.get("SMTP_FROM_EMAIL", Config.SMTP_FROM_EMAIL).strip() or username
    use_tls = os.environ.get("SMTP_USE_TLS", "1" if Config.SMTP_USE_TLS else "0").strip().lower() not in ("0", "false", "no")
    port = int(port_raw) if port_raw.isdigit() else 587
    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "from_email": from_email,
        "use_tls": use_tls,
        "configured": bool(host and from_email),
    }


def is_smtp_configured() -> bool:
    return _smtp_settings()["configured"]


def _log_email(
    db: sqlite3.Connection,
    recipient: str,
    subject: str,
    email_type: str,
    status: str,
    detail: str = "",
    borrowing_id: Optional[int] = None,
    dedup_key: Optional[str] = None,
) -> None:
    try:
        db.execute(
            """
            INSERT INTO Email_Log (recipient_email, subject, email_type, status, detail, borrowing_id, dedup_key)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (recipient[:160], subject[:200], email_type[:40], status[:40], detail[:400], borrowing_id, dedup_key),
        )
    except sqlite3.Error:
        pass


def _email_already_sent(db: sqlite3.Connection, dedup_key: Optional[str]) -> bool:
    if not dedup_key:
        return False
    row = db.execute(
        "SELECT 1 FROM Email_Log WHERE dedup_key = ? AND status = 'sent' LIMIT 1",
        (dedup_key,),
    ).fetchone()
    return row is not None


def _email_not_configured_logged(db: sqlite3.Connection, dedup_key: Optional[str]) -> bool:
    if not dedup_key:
        return False
    row = db.execute(
        "SELECT 1 FROM Email_Log WHERE dedup_key = ? AND status = 'not_configured' LIMIT 1",
        (dedup_key,),
    ).fetchone()
    return row is not None


def send_email(
    db: sqlite3.Connection,
    to_email: str,
    subject: str,
    body_text: str,
    email_type: str,
    borrowing_id: Optional[int] = None,
    dedup_key: Optional[str] = None,
) -> dict:
    """Send a plain-text email via SMTP when configured, and record the attempt in Email_Log."""
    if _email_already_sent(db, dedup_key):
        return {"sent": False, "status": "duplicate_skipped", "message": "Email already sent previously."}

    cfg = _smtp_settings()
    if not cfg["configured"]:
        if not _email_not_configured_logged(db, dedup_key):
            _log_email(
                db,
                to_email,
                subject,
                email_type,
                "not_configured",
                "SMTP environment variables (SMTP_HOST / SMTP_FROM_EMAIL) are not configured.",
                borrowing_id,
                dedup_key=dedup_key,
            )
        return {
            "sent": False,
            "status": "not_configured",
            "message": "Email queued in log (configure SMTP environment variables to deliver real emails).",
        }

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from_email"]
    msg["To"] = to_email
    msg.set_content(body_text)

    try:
        if cfg["port"] == 465 and not cfg["use_tls"]:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=12) as server:
                if cfg["username"] and cfg["password"]:
                    server.login(cfg["username"], cfg["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=12) as server:
                server.ehlo()
                if cfg["use_tls"]:
                    server.starttls()
                    server.ehlo()
                if cfg["username"] and cfg["password"]:
                    server.login(cfg["username"], cfg["password"])
                server.send_message(msg)

        _log_email(db, to_email, subject, email_type, "sent", "Delivered via SMTP.", borrowing_id, dedup_key=dedup_key)
        return {"sent": True, "status": "sent", "message": "Email sent successfully."}
    except Exception as exc:
        err_note = f"{type(exc).__name__}: {str(exc)}"[:300]
        _log_email(db, to_email, subject, email_type, "failed", err_note, borrowing_id, dedup_key=dedup_key)
        return {"sent": False, "status": "failed", "message": f"Email could not be delivered ({type(exc).__name__})."}


def send_approval_email(
    db: sqlite3.Connection,
    student_email: str,
    student_name: str,
    book_title: str,
    approved_duration_days: int,
    due_date: Optional[str] = None,
    borrowing_id: Optional[int] = None,
) -> dict:
    """Send the BookBridge approval confirmation email with collection location & timings."""
    subject = "Your BookBridge Book Request Has Been Approved!"
    duration_label = f"{int(approved_duration_days)} days"
    due_line = f"\nExpected Due Date: {due_date}\n" if due_date else ""
    body = (
        f"Dear Student ({student_name}),\n\n"
        "Your request to borrow the following book has been approved.\n\n"
        f"Book Name: {book_title}\n\n"
        f"Borrowing Duration: {duration_label}\n"
        f"{due_line}\n"
        "Collection Location:\n"
        f"{Config.COLLECTION_LOCATION}\n\n"
        "Collection Timings:\n"
        f"{Config.COLLECTION_TIMINGS}\n\n"
        "Please visit the collection location during the specified timings to collect your book.\n\n"
        "Thank you for using BookBridge!\n"
    )
    return send_email(db, student_email, subject, body, "borrow_approved", borrowing_id=borrowing_id)


def send_return_reminder_email(
    db: sqlite3.Connection,
    student_email: str,
    student_name: str,
    book_title: str,
    due_date: str,
    days_remaining: int,
    borrowing_id: int,
) -> dict:
    """Send automatic return reminder email 3 days or 2 days before the due date without duplicates."""
    days = int(days_remaining)
    due_clean = (due_date or "")[:10]
    email_type = f"reminder_{days}d"
    dedup_key = f"{email_type}:{int(borrowing_id)}:{due_clean}"
    subject = (
        f"BookBridge Reminder: '{book_title}' Is Due in {days} Days"
        if days == 3
        else f"BookBridge Reminder: Your Return Deadline for '{book_title}' Is Approaching"
    )
    lead = (
        f"This is a friendly reminder that your borrowed book is due in {days} days. Please plan to return it on time."
        if days == 3
        else f"Reminder: Your book return deadline is approaching ({days} days remaining)."
    )
    body = (
        f"Dear {student_name},\n\n"
        f"{lead}\n\n"
        f"Book Name: {book_title}\n"
        f"Due Date: {due_clean}\n\n"
        "Book Return Location:\n"
        f"{Config.COLLECTION_LOCATION}\n\n"
        "Collection Timings:\n"
        f"{Config.COLLECTION_TIMINGS}\n\n"
        "Thank you for using BookBridge!\n"
    )
    return send_email(db, student_email, subject, body, email_type, borrowing_id=borrowing_id, dedup_key=dedup_key)


def send_lost_report_response_email(
    db: sqlite3.Connection,
    student_email: str,
    student_name: str,
    book_title: str,
    status: str,
    librarian_response: str,
    borrowing_id: Optional[int] = None,
) -> dict:
    """Send the librarian's response to a student's lost-book report via email."""
    subject = f"BookBridge Lost Book Report Update: {book_title}"
    body = (
        f"Dear {student_name},\n\n"
        "The librarian has responded to your lost book report.\n\n"
        f"Book Name: {book_title}\n"
        f"Report Status: {status}\n\n"
        "Librarian Response:\n"
        f"{librarian_response}\n\n"
        "Library Desk Location:\n"
        f"{Config.COLLECTION_LOCATION}\n\n"
        "Office Timings:\n"
        f"{Config.COLLECTION_TIMINGS}\n\n"
        "Thank you for using BookBridge!\n"
    )
    return send_email(db, student_email, subject, body, "lost_report_response", borrowing_id=borrowing_id)
