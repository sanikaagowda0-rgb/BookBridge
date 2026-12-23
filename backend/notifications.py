"""Automatic date-based book return reminder generator and background scheduler."""

import sqlite3
import threading
from datetime import datetime
from typing import Optional

from backend.config import Config
from backend.database import get_connection
from backend.mailer import send_return_reminder_email

REMINDER_MESSAGES = {
    "reminder_3d": (
        "Book Due in 3 Days",
        "Your borrowed book is due in 3 days. Please plan to return it on time.",
    ),
    "reminder_2d": (
        "Return Deadline Approaching",
        "Reminder: Your book return deadline is approaching.",
    ),
    "reminder_0d": (
        "Book Due Today",
        "Today is your book return deadline. Please return your book.",
    ),
    "overdue": (
        "Overdue Book Notice",
        "Your borrowed book is overdue. Please return it as soon as possible.",
    ),
}

_scheduler_started = False
_scheduler_lock = threading.Lock()


def create_notification(
    db: sqlite3.Connection,
    user_id: int,
    notif_type: str,
    title: str,
    message: str,
    borrowing_id: Optional[int] = None,
    due_date_snapshot: Optional[str] = None,
) -> bool:
    """Insert a notification safely; returns False if an identical snapshot reminder already exists."""
    try:
        cur = db.execute(
            """
            INSERT OR IGNORE INTO Notifications (
                user_id, borrowing_id, notif_type, due_date_snapshot, title, message, is_read
            ) VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (int(user_id), borrowing_id, notif_type[:40], due_date_snapshot or "", title[:160], message[:500]),
        )
        return cur.rowcount > 0
    except sqlite3.Error:
        return False


def sync_due_date_notifications(db: Optional[sqlite3.Connection] = None, today_str: Optional[str] = None) -> int:
    """Generate date-based return reminders and 3d/2d reminder emails for active loans without duplicates.

    Uses `due_date_snapshot` (in Notifications) and `dedup_key` (in Email_Log) so if an extension
    is approved and `due_date` changes, fresh reminders are scheduled for the updated due date.
    """
    owns_conn = False
    if db is None:
        db = get_connection()
        owns_conn = True

    created_count = 0
    try:
        today = datetime.strptime(today_str, "%Y-%m-%d").date() if today_str else datetime.now().date()
        active_loans = db.execute(
            """
            SELECT br.borrowing_id, br.user_id, br.due_date, b.title,
                   u.full_name AS student_name, u.email AS student_email
            FROM Borrowings br
            JOIN Books b ON b.book_id = br.book_id
            JOIN Users u ON u.user_id = br.user_id
            WHERE br.status IN ('Issued', 'Borrowed') AND br.due_date IS NOT NULL AND br.due_date != ''
            """
        ).fetchall()

        for loan in active_loans:
            try:
                due_dt = datetime.strptime(loan["due_date"][:10], "%Y-%m-%d").date()
            except ValueError:
                continue

            due_clean = due_dt.strftime("%Y-%m-%d")
            days_left = (due_dt - today).days
            notif_type = None
            if days_left == 3:
                notif_type = "reminder_3d"
            elif days_left == 2:
                notif_type = "reminder_2d"
            elif days_left == 0:
                notif_type = "reminder_0d"
            elif days_left < 0:
                notif_type = "overdue"

            if not notif_type:
                continue

            base_title, base_msg = REMINDER_MESSAGES[notif_type]
            title = f"{base_title}: {loan['title']}"
            if notif_type == "overdue":
                overdue_days = abs(days_left)
                detail = f" ({overdue_days} {'day' if overdue_days == 1 else 'days'} overdue; due {due_clean})."
            else:
                detail = f" (Book: {loan['title']}, Due: {due_clean})."

            if create_notification(
                db,
                user_id=loan["user_id"],
                notif_type=notif_type,
                title=title,
                message=base_msg + detail,
                borrowing_id=loan["borrowing_id"],
                due_date_snapshot=due_clean,
            ):
                created_count += 1

            # Automatically email reminders 3 days and 2 days before the due date (deduplicated)
            if days_left in (3, 2) and loan["student_email"]:
                send_return_reminder_email(
                    db,
                    student_email=loan["student_email"],
                    student_name=loan["student_name"],
                    book_title=loan["title"],
                    due_date=due_clean,
                    days_remaining=days_left,
                    borrowing_id=loan["borrowing_id"],
                )
        return created_count
    finally:
        if owns_conn:
            db.close()


def clear_future_reminders_for_borrowing(db: sqlite3.Connection, borrowing_id: int, old_due_date: Optional[str]) -> None:
    """When an extension updates a due date, remove unread reminders tied to the old due date."""
    if not old_due_date:
        return
    db.execute(
        """
        DELETE FROM Notifications
        WHERE borrowing_id = ?
          AND notif_type IN ('reminder_3d', 'reminder_2d', 'reminder_0d', 'overdue')
          AND due_date_snapshot = ?
          AND is_read = 0
        """,
        (int(borrowing_id), old_due_date[:10]),
    )


def start_reminder_scheduler(interval_seconds: Optional[int] = None) -> None:
    """Start a single lightweight daemon thread that refreshes due-date reminders periodically."""
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True

    interval = max(60, int(interval_seconds or Config.REMINDER_CHECK_INTERVAL_SECONDS))

    def _loop() -> None:
        stop_event = threading.Event()
        while True:
            try:
                sync_due_date_notifications()
            except Exception:
                pass
            stop_event.wait(interval)

    t = threading.Thread(target=_loop, name="bookbridge-reminders", daemon=True)
    t.start()
