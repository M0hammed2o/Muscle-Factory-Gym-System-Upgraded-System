# app.py
# Muscle Factory Gym System (Flask + SQLite)
# Fingerprint integration: Flask calls .NET SecuGenScannerServiceNew over HTTP.
#
# IMPORTANT SECURITY NOTE:
# - Put real banking details, email addresses, and Gmail app password in config_local.py (local PC only).
# - Do NOT hardcode secrets inside this file.

from __future__ import annotations

import os
import re
import time
import signal
import threading
import sqlite3
import smtplib
from typing import Optional

import requests
from PIL import Image
import pytesseract

from email.mime.text import MIMEText
from datetime import datetime, date, timedelta
from calendar import monthrange

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    jsonify,
    session,
)

from apscheduler.schedulers.background import BackgroundScheduler

# Your modules
from payment_email_scanner import scan_payment_emails_and_mark_paid
from gmail_reader import (
    search_messages,
    get_gmail_service,
    get_message,
    download_attachments_from_message,
    mark_message_processed,
)

# ---------------- LOCAL CONFIG (SAFE LOCAL-ONLY) ----------------
try:
    import config_local as cfg
except ImportError:
    cfg = None


# ---------------- SMALL UTILITIES ----------------
def _to_bool(v, default: bool = False) -> bool:
    """Robust bool parsing (avoids bool('False') == True issues)."""
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "y", "on"):
        return True
    if s in ("0", "false", "no", "n", "off"):
        return False
    return default


# ---------------- APP ----------------
app = Flask(__name__)
app.secret_key = getattr(cfg, "FLASK_SECRET_KEY", "change_this_secret_key") if cfg else "change_this_secret_key"

# Use ONE source of truth for DB filename/path
DATABASE = getattr(cfg, "DATABASE", "gym.db") if cfg else "gym.db"
DB_PATH = os.path.join(os.path.dirname(__file__), DATABASE)

# ---------------- CONFIG DEFAULTS (fallback if config_local.py missing) ----------------
GYM_NAME = getattr(cfg, "GYM_NAME", "Muscle Factory") if cfg else "Muscle Factory"

BANK_ACCOUNT_NAME = getattr(cfg, "BANK_ACCOUNT_NAME", "Muscle Factory") if cfg else "Muscle Factory"
BANK_NAME = getattr(cfg, "BANK_NAME", "Standard Bank") if cfg else "Standard Bank"
BANK_ACCOUNT_NUMBER = getattr(cfg, "BANK_ACCOUNT_NUMBER", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"
BANK_BRANCH_CODE = getattr(cfg, "BANK_BRANCH_CODE", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"
PAYMENT_REFERENCE_INSTRUCTION = getattr(
    cfg,
    "PAYMENT_REFERENCE_INSTRUCTION",
    "Please use your Name + Surname as reference.",
) if cfg else "Please use your Name + Surname as reference."

SMTP_SERVER = getattr(cfg, "SMTP_SERVER", "smtp.gmail.com") if cfg else "smtp.gmail.com"
SMTP_PORT = int(getattr(cfg, "SMTP_PORT", 587)) if cfg else 587
SMTP_USER = getattr(cfg, "SMTP_USER", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"
SMTP_PASS = getattr(cfg, "SMTP_PASS", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"

OWNER_EMAIL = getattr(cfg, "OWNER_EMAIL", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"
OWNER_WIFE_EMAIL = getattr(cfg, "OWNER_WIFE_EMAIL", "REPLACE_IN_config_local") if cfg else "REPLACE_IN_config_local"

# Scanner service base URL
SCANNER_BASE_URL = getattr(cfg, "SCANNER_BASE_URL", "https://localhost:7076") if cfg else "https://localhost:7076"
SCANNER_VERIFY_SSL = _to_bool(getattr(cfg, "SCANNER_VERIFY_SSL", False), default=False) if cfg else False

# Common candidates (includes your running dev port)
SCANNER_CANDIDATES = getattr(
    cfg,
    "SCANNER_CANDIDATES",
    [
        "http://localhost:5196",
        "http://127.0.0.1:5196",
        "https://localhost:7076",
        "http://localhost:7076",
        "https://127.0.0.1:7076",
        "http://127.0.0.1:7076",
        "http://localhost:5001",
        "http://127.0.0.1:5001",
        "http://localhost:5002",
        "http://127.0.0.1:5002",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ],
) if cfg else [
    "http://localhost:5196",
    "http://127.0.0.1:5196",
    "https://localhost:7076",
    "http://localhost:7076",
    "https://127.0.0.1:7076",
    "http://127.0.0.1:7076",
    "http://localhost:5001",
    "http://127.0.0.1:5001",
    "http://localhost:5002",
    "http://127.0.0.1:5002",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]

# Feature flags
SCHEDULER_ENABLED = _to_bool(getattr(cfg, "SCHEDULER_ENABLED", True), default=True) if cfg else True
PAYMENT_SCANNER_ENABLED = _to_bool(getattr(cfg, "PAYMENT_SCANNER_ENABLED", False), default=False) if cfg else False

# NEW: separate switch for monthly statement job (fixes your undefined PDF_SCHEDULER_ENABLED)
STATEMENTS_SCHEDULER_ENABLED = _to_bool(getattr(cfg, "STATEMENTS_SCHEDULER_ENABLED", True), default=True) if cfg else True

# Gmail scanner settings (only used when PAYMENT_SCANNER_ENABLED = True)
GMAIL_PROCESSED_LABEL = getattr(cfg, "GMAIL_PROCESSED_LABEL", "NG_PROCESSED") if cfg else "NG_PROCESSED"
PAYMENT_SCAN_DAYS = int(getattr(cfg, "PAYMENT_SCAN_DAYS", 14)) if cfg else 14

SCANNER_ENROLL_TIMEOUT = int(getattr(cfg, "SCANNER_ENROLL_TIMEOUT", 60)) if cfg else 60
SCANNER_VERIFY_TIMEOUT = int(getattr(cfg, "SCANNER_VERIFY_TIMEOUT", 8)) if cfg else 8

LIVE_WAIT_MS = int(getattr(cfg, "LIVE_WAIT_MS", 8000)) if cfg else 8000
LIVE_POLL_MS = int(getattr(cfg, "LIVE_POLL_MS", 800)) if cfg else 800

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# ---------------- CHECK-IN PDF FOLDER ----------------
CHECKIN_PDF_ROOT = os.path.join(os.path.dirname(__file__), "check in list")
os.makedirs(CHECKIN_PDF_ROOT, exist_ok=True)


def _month_folder_for(d: date) -> str:
    # Example folder name: "February 2026"
    folder_name = d.strftime("%B %Y")
    path = os.path.join(CHECKIN_PDF_ROOT, folder_name)
    os.makedirs(path, exist_ok=True)
    return path


# Windows: point pytesseract to installed exe
TESSERACT_CMD = getattr(cfg, "TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe") if cfg else r"C:\Program Files\Tesseract-OCR\tesseract.exe"
if os.path.exists(TESSERACT_CMD):
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
else:
    print(f"[OCR] WARNING: tesseract.exe not found at: {TESSERACT_CMD}")

# ---------------- AUTO-SCAN STATE ----------------
AUTO_SCAN_ENABLED = False
_scan_lock = threading.Lock()

AUTO_SCAN_COOLDOWN_SECONDS = int(getattr(cfg, "AUTO_SCAN_COOLDOWN_SECONDS", 30)) if cfg else 30
_AUTO_LAST_CHECKIN_BY_CLIENT: dict[int, float] = {}

# Cooldown for single-scan (button) check-ins to prevent double-clicks
_SINGLE_SCAN_COOLDOWN_SECONDS = 15
_SINGLE_LAST_CHECKIN_BY_CLIENT: dict[int, float] = {}

# ---------------- REQUESTS SESSION ----------------
_http = requests.Session()

# ---------------- SCANNER URL CACHE ----------------
_SCANNER_LAST_OK_URL = None
_SCANNER_LAST_OK_AT = 0.0
_SCANNER_CACHE_SECONDS = 60
_scanner_url_lock = threading.Lock()

# ---------------- AUTO START CACHE ----------------
_SCANNER_AUTO_STARTED_AT = 0.0
_SCANNER_AUTO_START_CACHE_SECONDS = 30


# ---------------- DB HELPERS ----------------
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_conn():
    # Kept for compatibility, but now uses same DB_PATH (no split-brain DB)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def rows_to_dicts(rows):
    return [dict(r) for r in rows] if rows else []


def ensure_clients_email_exclude_column() -> None:
    """Adds clients.exclude_from_emails if it doesn't exist yet. Safe to run on startup."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(clients)")
    cols = [row[1] for row in cur.fetchall()]
    if "exclude_from_emails" not in cols:
        cur.execute("ALTER TABLE clients ADD COLUMN exclude_from_emails INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    conn.close()


def ensure_clients_billing_type_column() -> None:
    """Adds clients.billing_type if it doesn't exist yet. Safe to run on startup."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(clients)")
    cols = [row[1] for row in cur.fetchall()]
    if "billing_type" not in cols:
        cur.execute("ALTER TABLE clients ADD COLUMN billing_type TEXT NOT NULL DEFAULT 'per_session'")
        conn.commit()
    conn.close()


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            surname TEXT NOT NULL,
            cellphone TEXT,
            whatsapp TEXT,
            email TEXT,
            id_number TEXT,
            price_per_day REAL NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.commit()
    conn.close()

    # Migrations for older DBs
    ensure_clients_email_exclude_column()
    ensure_clients_billing_type_column()

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL,
            check_in_time TEXT NOT NULL,
            week_start_date TEXT NOT NULL,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL,
            billing_month TEXT NOT NULL, -- 'YYYY-MM'
            amount REAL NOT NULL,
            method TEXT,
            status TEXT NOT NULL, -- 'paid' or 'unpaid'
            created_at TEXT NOT NULL,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS supplements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            stock_qty INTEGER NOT NULL DEFAULT 0,
            low_stock_threshold INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS supplement_sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL,
            supplement_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            price_each REAL NOT NULL,
            sale_date TEXT NOT NULL,
            FOREIGN KEY (client_id) REFERENCES clients(id),
            FOREIGN KEY (supplement_id) REFERENCES supplements(id)
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS fingerprint_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL UNIQUE,
            template_base64 TEXT NOT NULL,
            quality INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS email_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER,                 -- NULL for owner/system emails
            email_type TEXT NOT NULL,          -- 'monthly_statement', 'monthly_report', 'low_stock', etc.
            email_key TEXT NOT NULL,           -- e.g. '2026-01' or '2026-01-31'
            recipient TEXT,                    -- email address (optional)
            sent_at TEXT NOT NULL
        )
        """
    )

    conn.commit()
    conn.close()


def get_client_visit_times_for_period(client_id: int, start_date_str: str, end_date_str: str, limit: int = 200):
    """
    Returns a list of strings like: '2026-01-05 06:42'
    """
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT check_in_time
        FROM visits
        WHERE client_id = ?
          AND date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
        ORDER BY check_in_time ASC
        LIMIT ?
        """,
        (client_id, start_date_str, end_date_str, int(limit)),
    )
    rows = cur.fetchall()
    conn.close()

    result = []
    for r in rows:
        iso = r["check_in_time"]
        d = iso_to_date_str(iso)
        t = iso_to_time_str(iso)[:5]  # HH:MM
        if d and t:
            result.append(f"{d} {t}")
    return result


def generate_checkin_pdf_for_date(target_date: date) -> str:
    """
    Generates a daily check-in PDF for the target date.
    Saves under: check in list/<Month Year>/<DD-MM-YYYY>.pdf
    Returns the full file path.
    """
    day_iso = target_date.isoformat()  # YYYY-MM-DD (used for DB query)
    file_name = target_date.strftime("%d-%m-%Y")  # Windows-safe filename
    month_folder = _month_folder_for(target_date)
    pdf_path = os.path.join(month_folder, f"{file_name}.pdf")

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT c.name, c.surname, v.check_in_time
        FROM visits v
        JOIN clients c ON c.id = v.client_id
        WHERE date(substr(v.check_in_time, 1, 10)) = ?
        ORDER BY v.check_in_time ASC
        """,
        (day_iso,),
    )
    rows = cur.fetchall()
    conn.close()

    # Lazy import so app still runs even if reportlab isn't installed yet
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(pdf_path, pagesize=A4)
    width, height = A4

    display_date = target_date.strftime("%d/%m/%Y")

    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, height - 50, f"{GYM_NAME} - Daily Check-in List")
    c.setFont("Helvetica", 12)
    c.drawString(40, height - 70, f"Date: {display_date}")

    # Header row
    y = height - 110
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, y, "No.")
    c.drawString(80, y, "Name")
    c.drawString(260, y, "Surname")
    c.drawString(420, y, "Time")
    y -= 15
    c.line(40, y, width - 40, y)
    y -= 18

    c.setFont("Helvetica", 11)

    if rows:
        for i, r in enumerate(rows, start=1):
            if y < 60:
                c.showPage()
                y = height - 60

                # repeat header on new page
                c.setFont("Helvetica-Bold", 11)
                c.drawString(40, y, "No.")
                c.drawString(80, y, "Name")
                c.drawString(260, y, "Surname")
                c.drawString(420, y, "Time")
                y -= 15
                c.line(40, y, width - 40, y)
                y -= 18
                c.setFont("Helvetica", 11)

            time_str = iso_to_time_str(r["check_in_time"])[:5]  # HH:MM
            c.drawString(40, y, str(i))
            c.drawString(80, y, r["name"])
            c.drawString(260, y, r["surname"])
            c.drawString(420, y, time_str)
            y -= 16
    else:
        c.drawString(40, y, "No check-ins recorded for this day.")

    c.save()
    return pdf_path


def generate_daily_checkin_pdf():
    """Generates today's PDF (used by the scheduler)."""
    return generate_checkin_pdf_for_date(date.today())


# ---------------- DATE/TIME HELPERS ----------------
def get_week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def get_month_start_and_end(target_date: date):
    first_day = date(target_date.year, target_date.month, 1)
    last_day_num = monthrange(target_date.year, target_date.month)[1]
    last_day = date(target_date.year, target_date.month, last_day_num)
    return first_day, last_day


def get_current_billing_month_str() -> str:
    today = date.today()
    return f"{today.year}-{today.month:02d}"


def iso_to_time_str(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%H:%M:%S")
    except Exception:
        if "T" in iso_str and len(iso_str) >= 19:
            return iso_str.split("T", 1)[1][:8]
        return ""


def iso_to_date_str(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return iso_str[:10]


# ---------------- BILLING HELPERS ----------------
def month_is_paid(client_id: int, billing_month: str) -> bool:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT 1
        FROM payments
        WHERE client_id = ?
          AND billing_month = ?
          AND status = 'paid'
        LIMIT 1
        """,
        (client_id, billing_month),
    )
    row = cur.fetchone()
    conn.close()
    return row is not None


def get_client_totals_for_period(
    client_id: int,
    start_date_str: str,
    end_date_str: str,
    billing_month: Optional[str] = None,
) -> dict:
    """
    Returns: visit_count, gym_total, supplements_total, grand_total, paid_total, balance_due
    NOTE: billing_month defaults to CURRENT month if not provided.
    """
    if not billing_month:
        billing_month = get_current_billing_month_str()

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            COUNT(v.id) AS visit_count,
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type
        FROM clients c
        LEFT JOIN visits v
            ON v.client_id = c.id
           AND date(substr(v.check_in_time, 1, 10)) BETWEEN ? AND ?
        WHERE c.id = ?
        GROUP BY c.id
        """,
        (start_date_str, end_date_str, client_id),
    )
    vr = cur.fetchone()
    visit_count = int(vr["visit_count"] or 0) if vr else 0
    price_per_day = float(vr["price_per_day"] or 0.0) if vr else 0.0
    billing_type = (vr["billing_type"] or "per_session") if vr else "per_session"
    if billing_type == "monthly":
        gym_total = price_per_day if visit_count > 0 else 0.0
    else:
        gym_total = visit_count * price_per_day

    cur.execute(
        """
        SELECT COALESCE(SUM(ss.quantity * ss.price_each), 0) AS supplements_total
        FROM supplement_sales ss
        WHERE ss.client_id = ?
          AND date(substr(ss.sale_date, 1, 10)) BETWEEN ? AND ?
        """,
        (client_id, start_date_str, end_date_str),
    )
    sr = cur.fetchone()
    supplements_total = float(sr["supplements_total"] or 0.0) if sr else 0.0

    cur.execute(
        """
        SELECT COALESCE(SUM(amount), 0) AS paid_total
        FROM payments
        WHERE client_id = ?
          AND billing_month = ?
          AND status = 'paid'
        """,
        (client_id, billing_month),
    )
    pr = cur.fetchone()
    paid_total = float(pr["paid_total"] or 0.0) if pr else 0.0

    conn.close()

    grand_total = gym_total + supplements_total
    balance_due = grand_total - paid_total
    if balance_due < 0:
        balance_due = 0.0

    return {
        "visit_count": visit_count,
        "price_per_day": price_per_day,
        "gym_total": gym_total,
        "supplements_total": supplements_total,
        "grand_total": grand_total,
        "paid_total": paid_total,
        "balance_due": balance_due,
    }


# ---------------- FINGERPRINT HELPERS (.NET SERVICE) ----------------
def _scanner_probe(base_url: str) -> bool:
    """Check if the SecuGen service is reachable by hitting its health endpoint.
    Only accepts HTTP 200 or 503 (service up but SDK not ready) as 'online'.
    HTTP 404 from a random web server would previously cause a false positive.
    """
    try:
        r = _http.get(f"{base_url}/api/fingerprint/health", verify=SCANNER_VERIFY_SSL, timeout=2)
        return r.status_code in (200, 503)
    except Exception:
        return False


def ensure_scanner_url(force_probe: bool = False) -> str:
    global SCANNER_BASE_URL, _SCANNER_LAST_OK_URL, _SCANNER_LAST_OK_AT

    with _scanner_url_lock:
        now = time.time()
        if not force_probe and _SCANNER_LAST_OK_URL and (now - _SCANNER_LAST_OK_AT) < _SCANNER_CACHE_SECONDS:
            return _SCANNER_LAST_OK_URL

        if _scanner_probe(SCANNER_BASE_URL):
            _SCANNER_LAST_OK_URL = SCANNER_BASE_URL
            _SCANNER_LAST_OK_AT = now
            return SCANNER_BASE_URL

        for candidate in SCANNER_CANDIDATES:
            if _scanner_probe(candidate):
                SCANNER_BASE_URL = candidate
                _SCANNER_LAST_OK_URL = candidate
                _SCANNER_LAST_OK_AT = now
                print(f"[SCANNER] Auto-detected scanner service at: {SCANNER_BASE_URL}")
                return SCANNER_BASE_URL

        _SCANNER_LAST_OK_URL = None
        _SCANNER_LAST_OK_AT = 0.0
        print("[SCANNER] Could not auto-detect scanner service. Check SecuGenScannerServiceNew port/protocol.")
        return SCANNER_BASE_URL


def scanner_auto_start() -> None:
    global _SCANNER_AUTO_STARTED_AT
    now = time.time()
    if (now - _SCANNER_AUTO_STARTED_AT) < _SCANNER_AUTO_START_CACHE_SECONDS:
        return

    base = ensure_scanner_url()
    url = f"{base}/api/fingerprint/auto/start"
    try:
        r = _http.post(url, verify=SCANNER_VERIFY_SSL, timeout=3)
        if r.status_code in (200, 204):
            _SCANNER_AUTO_STARTED_AT = now
    except Exception:
        pass


def scanner_enroll() -> dict:
    base = ensure_scanner_url()
    url = f"{base}/api/fingerprint/capture-template"
    r = _http.post(url, verify=SCANNER_VERIFY_SSL, timeout=SCANNER_ENROLL_TIMEOUT)
    r.raise_for_status()
    return r.json() if r.content else {}


def scanner_get_live_template(wait_ms: int = LIVE_WAIT_MS, poll_ms: int = LIVE_POLL_MS) -> dict:
    scanner_auto_start()

    base = ensure_scanner_url()
    url = f"{base}/api/fingerprint/auto/latest"

    start = time.time()
    while True:
        try:
            r = _http.get(url, verify=SCANNER_VERIFY_SSL, timeout=3)
            r.raise_for_status()
            data = r.json() if r.content else {}
        except Exception:
            data = {"success": False, "has_data": False}

        if data.get("has_data"):
            return data

        if (time.time() - start) * 1000.0 >= float(wait_ms):
            return {"success": True, "has_data": False}

        time.sleep(max(0.05, poll_ms / 1000.0))


def scanner_verify_two_templates(stored_template_base64: str, live_template_base64: str) -> dict:
    base = ensure_scanner_url()
    url = f"{base}/api/fingerprint/verify"
    payload = {
        "stored_template_base64": stored_template_base64,
        "live_template_base64": live_template_base64,
    }
    r = _http.post(url, json=payload, verify=SCANNER_VERIFY_SSL, timeout=SCANNER_VERIFY_TIMEOUT)
    r.raise_for_status()
    return r.json() if r.content else {}


def extract_is_match(result: dict) -> bool:
    if not isinstance(result, dict):
        return False
    if "isMatch" in result:
        return bool(result.get("isMatch"))
    if "match" in result:
        return bool(result.get("match"))
    if "matched" in result:
        return bool(result.get("matched"))
    if "matchScore" in result and result.get("matchScore") is not None:
        try:
            return float(result.get("matchScore")) > 0
        except Exception:
            return False
    return False


# ---------------- SUPPLEMENTS HELPERS ----------------
def get_client_supplements_for_period(client_id: int, start_date_str: str, end_date_str: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s.name,
               SUM(ss.quantity) AS qty,
               ss.price_each
        FROM supplement_sales ss
        JOIN supplements s ON s.id = ss.supplement_id
        WHERE ss.client_id = ?
          AND date(substr(ss.sale_date, 1, 10)) BETWEEN ? AND ?
        GROUP BY s.id, s.name, ss.price_each
        ORDER BY s.name
        """,
        (client_id, start_date_str, end_date_str),
    )
    rows = cur.fetchall()
    conn.close()

    result = []
    total = 0.0
    for r in rows:
        qty = r["qty"] or 0
        price_each = r["price_each"] or 0.0
        line_total = qty * price_each
        total += line_total
        result.append(
            {"name": r["name"], "qty": qty, "price_each": price_each, "line_total": line_total}
        )
    return result, total


# ---------------- EMAIL HELPERS ----------------
def _email_already_sent(email_type: str, email_key: str, client_id: Optional[int] = None, recipient: Optional[str] = None) -> bool:
    """
    Safer NULL logic than (client_id IS ? OR client_id = ?) etc.
    """
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT 1
        FROM email_log
        WHERE email_type = ?
          AND email_key = ?
          AND (
                (? IS NULL AND client_id IS NULL)
             OR (? IS NOT NULL AND client_id = ?)
          )
          AND (
                (? IS NULL AND recipient IS NULL)
             OR (? IS NOT NULL AND recipient = ?)
          )
        LIMIT 1
        """,
        (email_type, email_key,
         client_id, client_id, client_id,
         recipient, recipient, recipient),
    )
    row = cur.fetchone()
    conn.close()
    return row is not None


def _log_email_sent(email_type: str, email_key: str, client_id: Optional[int] = None, recipient: Optional[str] = None) -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO email_log (client_id, email_type, email_key, recipient, sent_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (client_id, email_type, email_key, recipient, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def send_owner_monthly_report_via_email(month_label: str, report_data: list[dict]) -> None:
    if _email_already_sent("monthly_report", month_label, client_id=None, recipient=OWNER_EMAIL):
        print(f"[EMAIL] Owner monthly report already sent for {month_label}. Skipping.")
        return

    subject = f"{GYM_NAME} - Monthly Report ({month_label})"

    rows_html = ""
    for row in report_data:
        status_text = "Paid" if row.get("is_paid") else "Unpaid"
        rows_html += f"""
        <tr>
            <td>{row['name']} {row['surname']}</td>
            <td style="text-align:center;">{row['visit_count']}</td>
            <td style="text-align:right;">R{row['price_per_day']:.2f}</td>
            <td style="text-align:right;">R{row['session_total']:.2f}</td>
            <td style="text-align:right;">R{row['supplements_total']:.2f}</td>
            <td style="text-align:right;">R{row['grand_total']:.2f}</td>
            <td style="text-align:center;">{status_text}</td>
        </tr>
        """

    html_body = f"""
    <html>
      <body>
        <h2>{GYM_NAME} - Monthly Report</h2>
        <p>Month: {month_label}</p>
        <table border="1" cellpadding="6" cellspacing="0" style="border-collapse:collapse;">
          <thead>
            <tr>
              <th>Client</th>
              <th>Visits</th>
              <th>Price/day (R)</th>
              <th>Sessions Total (R)</th>
              <th>Supplements (R)</th>
              <th>Grand Total (R)</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {rows_html}
          </tbody>
        </table>
      </body>
    </html>
    """

    msg = MIMEText(html_body, "html")
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = OWNER_EMAIL
    msg["Cc"] = OWNER_WIFE_EMAIL
    recipients = [OWNER_EMAIL, OWNER_WIFE_EMAIL]

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, recipients, msg.as_string())

    _log_email_sent("monthly_report", month_label, client_id=None, recipient=OWNER_EMAIL)


def build_monthly_statement_text(
    client,
    month_start_str: str,
    month_end_str: str,
    visit_count: int,
    gym_total: float,
    supplement_rows: list[dict],
    supplement_total: float,
    grand_total: float,
    visit_times: list[str] | None = None,
) -> str:
    billing_type = client.get("billing_type") or "per_session"
    rate = float(client.get("price_per_day") or 0.0)

    lines = [
        f"Assalaamu Alaikum / Hi {client['name']} {client['surname']},",
        "",
        f"This is your monthly gym statement for {GYM_NAME}.",
        f"Period: {month_start_str} to {month_end_str}",
        "",
        f"You attended gym {visit_count} time(s) this month.",
    ]

    if billing_type == "monthly":
        lines.append(f"Billing: Monthly subscription — R{rate:.2f}/month (flat rate)")
        lines.append(f"Monthly gym fee: R{gym_total:.2f}")
    else:
        lines.append(f"Rate per session: R{rate:.2f}")
        lines.append(f"Total for gym visits: R{gym_total:.2f}")

    lines.append("")

    if visit_times:
        lines.append("Visit dates & times:")
        for vt in visit_times:
            lines.append(f" - {vt}")
        lines.append("")

    if supplement_rows:
        lines.append("Supplements this month:")
        for row in supplement_rows:
            lines.append(f" - {row['name']} x{row['qty']} @ R{row['price_each']:.2f} = R{row['line_total']:.2f}")
        lines.append(f"Total for supplements: R{supplement_total:.2f}")
        lines.append("")

    lines.extend(
        [
            f"Grand total due: R{grand_total:.2f}",
            "",
            "EFT:",
            f"Account name: {BANK_ACCOUNT_NAME}",
            f"Bank: {BANK_NAME}",
            f"Account number: {BANK_ACCOUNT_NUMBER}",
            f"Branch code: {BANK_BRANCH_CODE}",
            PAYMENT_REFERENCE_INSTRUCTION,
            "",
            f"JazakAllah / Thank you,\n{GYM_NAME}",
        ]
    )
    return "\n".join(lines)


def send_monthly_statement_email(
    client,
    billing_month: str,
    month_start_str: str,
    month_end_str: str,
    visit_count: int,
    gym_total: float,
    supplement_rows: list[dict],
    supplement_total: float,
    grand_total: float,
    force: bool = False,
) -> None:
    if not client["email"]:
        return

    email_key = billing_month

    # ✅ Keep anti-duplicate protection unless force=True
    if (not force) and _email_already_sent(
        "monthly_statement",
        email_key,
        client_id=int(client["id"]),
        recipient=client["email"],
    ):
        print(f"[EMAIL] Monthly statement already sent to client {client['id']} for {email_key}. Skipping.")
        return

    visit_times = get_client_visit_times_for_period(client["id"], month_start_str, month_end_str)

    subject = f"{GYM_NAME} - Monthly Statement ({month_start_str} to {month_end_str})"
    body = build_monthly_statement_text(
        client,
        month_start_str,
        month_end_str,
        visit_count,
        gym_total,
        supplement_rows,
        supplement_total,
        grand_total,
        visit_times=visit_times,
    )

    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = client["email"]

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)

    # ✅ Only log the normal send (so force can re-send again later if needed)
    if not force:
        _log_email_sent("monthly_statement", email_key, client_id=int(client["id"]), recipient=client["email"])


# ---------------- OCR HELPERS (for screenshots / EFT proof images) ----------------
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def _is_image_file(path: str) -> bool:
    ext = os.path.splitext(path.lower())[1]
    return ext in ALLOWED_IMAGE_EXTENSIONS


def preprocess_for_ocr(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    img = img.resize((w * 2, h * 2), Image.LANCZOS)
    gray = img.convert("L")
    threshold = 165
    bw = gray.point(lambda p: 255 if p > threshold else 0)
    return bw


def ocr_image_to_text(image_path: str) -> str:
    if not _is_image_file(image_path):
        raise ValueError("Only image files are supported for OCR (png/jpg/jpeg/webp/bmp/tiff).")

    with Image.open(image_path) as img:
        img = preprocess_for_ocr(img)
        config = r"--oem 3 --psm 6"
        text = pytesseract.image_to_string(img, config=config)

    text = text or ""
    text = text.replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def normalize_text(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def text_contains_name_surname(ocr_text: str, name: str, surname: str) -> bool:
    t = normalize_text(ocr_text)
    n = normalize_text(name)
    sn = normalize_text(surname)
    if not n or not sn:
        return False
    if f"{n} {sn}" in t:
        return True
    if f"{sn} {n}" in t:
        return True
    return (n in t) and (sn in t)


def extract_amount(ocr_text: str) -> float | None:
    if not ocr_text:
        return None
    t = ocr_text.replace("\n", " ")
    pattern = re.compile(r"(?:\bR\b\s*)?(\d[\d\s,]*[.,]\d{2})")

    candidates = []
    for m in pattern.finditer(t):
        raw = m.group(1).replace(" ", "")
        if raw.count(",") >= 1 and raw.count(".") == 0:
            raw = raw.replace(".", "")
            raw = raw.replace(",", ".")
        else:
            raw = raw.replace(",", "")
        try:
            val = float(raw)
            if 1.0 <= val <= 50000.0:
                candidates.append(val)
        except ValueError:
            continue
    return max(candidates) if candidates else None


def _load_active_clients_for_matching():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name, surname FROM clients WHERE is_active = 1")
    rows = cur.fetchall()
    conn.close()
    return rows


def _mark_client_paid(client_id: int, billing_month: str, amount: float, method: str) -> None:
    conn = get_db()
    cur = conn.cursor()
    now = datetime.now().isoformat()
    cur.execute(
        """
        INSERT INTO payments (client_id, billing_month, amount, method, status, created_at)
        VALUES (?, ?, ?, ?, 'paid', ?)
        """,
        (client_id, billing_month, float(amount or 0.0), method, now),
    )
    conn.commit()
    conn.close()


# ---------------- MONTH NAV HELPERS (used by report/payments) ----------------
def _parse_billing_month(month_str: str | None) -> str:
    """Returns safe billing_month 'YYYY-MM'. Defaults to current month if invalid/missing."""
    if month_str and re.fullmatch(r"\d{4}-\d{2}", month_str.strip()):
        return month_str.strip()
    return get_current_billing_month_str()


def _month_start_end_from_billing_month(billing_month: str) -> tuple[str, str]:
    y, m = billing_month.split("-")
    y = int(y)
    m = int(m)
    first = date(y, m, 1)
    last_day_num = monthrange(y, m)[1]
    last = date(y, m, last_day_num)
    return first.isoformat(), last.isoformat()


def _shift_month(billing_month: str, delta_months: int) -> str:
    y, m = billing_month.split("-")
    y = int(y)
    m = int(m)
    idx = y * 12 + (m - 1) + delta_months
    ny = idx // 12
    nm = (idx % 12) + 1
    return f"{ny:04d}-{nm:02d}"


# ---------------- ROUTES ----------------
@app.get("/health")
def health():
    return jsonify({"ok": True})


@app.get("/scanner/health")
def scanner_health():
    base = ensure_scanner_url(force_probe=True)
    try:
        for path in ["/api/fingerprint/health", "/swagger/index.html"]:
            try:
                r = _http.get(f"{base}{path}", verify=SCANNER_VERIFY_SSL, timeout=3, allow_redirects=True)
                if r.status_code in (200, 204, 400, 401, 403, 404, 405):
                    return jsonify({"ok": True, "base_url": base, "path": path, "status_code": r.status_code})
            except Exception:
                continue
        return jsonify({"ok": False, "base_url": base, "error": "No known health endpoint responded"}), 500
    except Exception as e:
        return jsonify({"ok": False, "base_url": base, "error": str(e)}), 500


@app.route("/")
def index():
    return redirect(url_for("checkin"))

# ---- Clients ----
@app.route("/clients", methods=["GET", "POST"])
def clients():
    conn = get_db()
    cur = conn.cursor()

    COOLDOWN_SECONDS = 10

    if request.method == "POST":
        now_ts = time.time()
        last = session.get("last_add_client_ts", 0.0)
        if now_ts - last < COOLDOWN_SECONDS:
            flash("Please wait a few seconds before adding another client.", "warning")
            conn.close()
            return redirect(url_for("clients"))
        session["last_add_client_ts"] = now_ts

        name = request.form.get("name", "").strip()
        surname = request.form.get("surname", "").strip()
        cellphone = request.form.get("cellphone", "").strip()
        whatsapp = request.form.get("whatsapp", "").strip()
        email_addr = request.form.get("email", "").strip()
        id_number = request.form.get("id_number", "").strip()
        price_per_day = request.form.get("price_per_day", "").strip()
        billing_type = request.form.get("billing_type", "per_session").strip()
        if billing_type not in ("per_session", "monthly"):
            billing_type = "per_session"

        if not name or not surname:
            flash("Name and surname are required.", "danger")
        else:
            try:
                price = float(price_per_day) if price_per_day else 0.0
            except ValueError:
                price = 0.0

            cur.execute(
                """
                INSERT INTO clients (name, surname, cellphone, whatsapp, email, id_number, price_per_day, billing_type, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (name, surname, cellphone, whatsapp, email_addr, id_number, price, billing_type),
            )
            conn.commit()
            conn.close()
            flash("Client added successfully.", "success")
            return redirect(url_for("clients"))

    cur.execute(
        """
        SELECT c.*,
               COALESCE(c.billing_type, 'per_session') AS billing_type,
               (SELECT 1 FROM fingerprint_templates ft
                WHERE ft.client_id = c.id LIMIT 1) AS has_fingerprint
        FROM clients c
        WHERE c.is_active = 1
        ORDER BY c.name, c.surname
        """
    )
    rows = cur.fetchall()
    clients_list = rows_to_dicts(rows)
    conn.close()
    return render_template("clients.html", clients=clients_list)


@app.route("/clients/delete/<int:client_id>", methods=["POST"])
def delete_client(client_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE clients SET is_active = 0 WHERE id = ?", (client_id,))
    conn.commit()
    conn.close()
    flash("Client profile deleted (archived).")
    return redirect(url_for("clients"))


@app.route("/clients/edit/<int:client_id>", methods=["GET", "POST"])
def edit_client(client_id: int):
    conn = get_db()
    cur = conn.cursor()

    if request.method == "GET":
        cur.execute("SELECT * FROM clients WHERE id=? AND is_active=1", (client_id,))
        row = cur.fetchone()
        conn.close()
        if not row:
            flash("Client not found.", "warning")
            return redirect(url_for("clients"))
        # Convert to dict so template can safely use .get()
        client = dict(row)
        client.setdefault("billing_type", "per_session")
        return render_template("edit_client.html", client=client)

    name = request.form.get("name", "").strip()
    surname = request.form.get("surname", "").strip()
    cellphone = request.form.get("cellphone", "").strip()
    whatsapp = request.form.get("whatsapp", "").strip()
    email_addr = request.form.get("email", "").strip()
    id_number = request.form.get("id_number", "").strip()
    price_per_day = request.form.get("price_per_day", "0").strip()
    billing_type = request.form.get("billing_type", "per_session").strip()
    if billing_type not in ("per_session", "monthly"):
        billing_type = "per_session"

    try:
        price = float(price_per_day)
    except ValueError:
        price = 0.0

    cur.execute(
        """
        UPDATE clients
        SET name=?, surname=?, cellphone=?, whatsapp=?, email=?, id_number=?, price_per_day=?, billing_type=?
        WHERE id=? AND is_active=1
        """,
        (name, surname, cellphone, whatsapp, email_addr, id_number, price, billing_type, client_id),
    )
    conn.commit()
    conn.close()

    flash("Client updated.", "success")
    return redirect(url_for("clients"))


# ---- Fingerprint enroll/remove ----
@app.route("/fingerprint/enroll/<int:client_id>", methods=["POST"])
def enroll_fingerprint_for_client(client_id: int):
    try:
        data = scanner_enroll()
    except Exception as e:
        flash(f"Enroll failed: {e}")
        return redirect(url_for("clients"))

    template_b64 = data.get("template_base64") or data.get("templateBase64") or data.get("TemplateBase64")
    quality = int(data.get("quality", 0) or data.get("Quality", 0))

    if not template_b64:
        flash("Enroll failed: no template returned.")
        return redirect(url_for("clients"))

    conn = get_db()
    cur = conn.cursor()
    now = datetime.now().isoformat()

    cur.execute(
        """
        INSERT INTO fingerprint_templates (client_id, template_base64, quality, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(client_id) DO UPDATE SET
            template_base64=excluded.template_base64,
            quality=excluded.quality,
            created_at=excluded.created_at
        """,
        (client_id, template_b64, quality, now),
    )

    conn.commit()
    conn.close()

    flash(f"Fingerprint enrolled (quality {quality}).")
    return redirect(url_for("clients"))


@app.route("/fingerprint/remove/<int:client_id>", methods=["POST"])
def remove_fingerprint_for_client(client_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM fingerprint_templates WHERE client_id = ?", (client_id,))
    conn.commit()
    conn.close()
    flash("Fingerprint removed for client.")
    return redirect(url_for("clients"))


# ---- Check-in ----
@app.route("/checkin", methods=["GET", "POST"])
def checkin():
    conn = get_db()
    cur = conn.cursor()

    if request.method == "POST":
        client_id = request.form.get("client_id")
        if not client_id:
            flash("Please select a client.")
            conn.close()
            return redirect(url_for("checkin"))

        now = datetime.now()
        week_start = get_week_start(now.date())

        cur.execute(
            """
            INSERT INTO visits (client_id, check_in_time, week_start_date)
            VALUES (?, ?, ?)
            """,
            (client_id, now.isoformat(), week_start.isoformat()),
        )
        conn.commit()

        cur.execute("SELECT name, surname FROM clients WHERE id = ?", (client_id,))
        client = cur.fetchone()
        conn.close()

        flash(
            f"{client['name']} {client['surname']} checked in at {now.strftime('%H:%M:%S')}."
            if client else f"Client checked in at {now.strftime('%H:%M:%S')}."
        )
        return redirect(url_for("checkin"))

    cur.execute("SELECT * FROM clients WHERE is_active = 1 ORDER BY name, surname")
    clients_list = cur.fetchall()

    today_str = date.today().isoformat()
    cur.execute(
        """
        SELECT c.name, c.surname, v.check_in_time
        FROM visits v
        JOIN clients c ON c.id = v.client_id
        WHERE date(substr(v.check_in_time, 1, 10)) = ?
        ORDER BY v.check_in_time DESC
        """,
        (today_str,),
    )
    rows = cur.fetchall()

    todays_checkins = [
        {
            "name": r["name"],
            "surname": r["surname"],
            "check_in_time": r["check_in_time"],
            "check_time": iso_to_time_str(r["check_in_time"]),
        }
        for r in rows
    ]

    # Dashboard stats
    billing_month = get_current_billing_month_str()
    month_start, month_end = get_month_start_and_end(date.today())
    month_start_str = month_start.isoformat()
    month_end_str = month_end.isoformat()

    cur.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE billing_month=? AND status='paid'",
        (billing_month,),
    )
    month_collected = float(cur.fetchone()[0] or 0.0)

    cur.execute(
        """
        SELECT
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COALESCE(v.visit_count, 0) AS visit_count,
            COALESCE(p.paid, 0) AS paid
        FROM clients c
        LEFT JOIN (
            SELECT client_id, COUNT(*) AS visit_count
            FROM visits WHERE date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) v ON v.client_id = c.id
        LEFT JOIN (
            SELECT client_id, SUM(amount) AS paid
            FROM payments WHERE billing_month=? AND status='paid'
            GROUP BY client_id
        ) p ON p.client_id = c.id
        WHERE c.is_active = 1
        """,
        (month_start_str, month_end_str, billing_month),
    )
    month_outstanding = 0.0
    for or_ in cur.fetchall():
        vc = int(or_["visit_count"] or 0)
        ppd = float(or_["price_per_day"] or 0.0)
        bt = or_["billing_type"] or "per_session"
        paid = float(or_["paid"] or 0.0)
        owed = (ppd if vc > 0 else 0.0) if bt == "monthly" else (vc * ppd)
        month_outstanding += max(0.0, owed - paid)

    cur.execute(
        """
        SELECT name, stock_qty, low_stock_threshold FROM supplements
        WHERE is_active=1 AND low_stock_threshold > 0 AND stock_qty <= low_stock_threshold
        """,
    )
    low_stock_items = [
        {"name": r["name"], "stock_qty": r["stock_qty"], "threshold": r["low_stock_threshold"]}
        for r in cur.fetchall()
    ]

    conn.close()

    return render_template(
        "checkin.html",
        clients=clients_list,
        todays_checkins=todays_checkins,
        today_label=date.today().strftime("%Y-%m-%d"),
        today_count=len(todays_checkins),
        billing_month=billing_month,
        month_collected=month_collected,
        month_outstanding=month_outstanding,
        low_stock_items=low_stock_items,
    )


@app.post("/checkin/pdf/regenerate")
def regenerate_checkin_pdf():
    date_str = (request.form.get("date") or "").strip()  # expects YYYY-MM-DD from <input type="date">

    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        flash("Invalid date. Please use the date picker.", "danger")
        return redirect(url_for("checkin"))

    try:
        path = generate_checkin_pdf_for_date(target)
        flash(f"PDF generated: {os.path.basename(path)}", "success")
    except Exception as e:
        flash(f"Failed to generate PDF: {e}", "danger")

    return redirect(url_for("checkin"))


# ---- Fingerprint single-scan check-in ----
@app.route("/fingerprint/checkin", methods=["POST"])
def fingerprint_checkin():
    if not _scan_lock.acquire(blocking=False):
        flash("Scanner is busy. Please wait 1–2 seconds and try again.")
        return redirect(url_for("checkin"))

    try:
        base = ensure_scanner_url()
        if not _scanner_probe(base):
            flash("Scanner service is offline. Use manual check-in.")
            return redirect(url_for("checkin"))

        conn = get_db()
        cur = conn.cursor()

        cur.execute(
            """
            SELECT ft.client_id, ft.template_base64, c.name, c.surname
            FROM fingerprint_templates ft
            JOIN clients c ON c.id = ft.client_id
            WHERE c.is_active = 1
            ORDER BY c.name, c.surname
            """
        )
        templates = cur.fetchall()

        if not templates:
            conn.close()
            flash("No fingerprints enrolled yet.")
            return redirect(url_for("checkin"))

        live = scanner_get_live_template(wait_ms=LIVE_WAIT_MS, poll_ms=LIVE_POLL_MS)
        if not live.get("has_data"):
            conn.close()
            flash("No fingerprint captured. Please place finger properly and try again.")
            return redirect(url_for("checkin"))

        live_b64 = live.get("template_base64")
        if not live_b64:
            conn.close()
            flash("Live scan failed (no template). Try again.")
            return redirect(url_for("checkin"))

        matched = None
        for t in templates:
            try:
                result = scanner_verify_two_templates(t["template_base64"], live_b64)
            except Exception as e:
                conn.close()
                flash(f"Scanner verify error: {e}")
                return redirect(url_for("checkin"))

            if extract_is_match(result):
                matched = t
                break

        if not matched:
            conn.close()
            flash("No match found. Try again.", "warning")
            return redirect(url_for("checkin"))

        # Cooldown — prevent double check-ins from double-clicking the scan button
        now_ts = time.time()
        cid = int(matched["client_id"])
        last_ts = float(_SINGLE_LAST_CHECKIN_BY_CLIENT.get(cid, 0.0) or 0.0)
        if (now_ts - last_ts) < _SINGLE_SCAN_COOLDOWN_SECONDS:
            conn.close()
            remaining = int(_SINGLE_SCAN_COOLDOWN_SECONDS - (now_ts - last_ts) + 0.999)
            flash(f"{matched['name']} {matched['surname']} already checked in recently. Please wait {remaining}s.", "warning")
            return redirect(url_for("checkin"))

        now = datetime.now()
        week_start = get_week_start(now.date())

        cur.execute(
            """
            INSERT INTO visits (client_id, check_in_time, week_start_date)
            VALUES (?, ?, ?)
            """,
            (matched["client_id"], now.isoformat(), week_start.isoformat()),
        )
        conn.commit()
        conn.close()

        _SINGLE_LAST_CHECKIN_BY_CLIENT[cid] = now_ts
        flash(f"{matched['name']} {matched['surname']} checked in at {now.strftime('%H:%M:%S')} (fingerprint).", "success")
        return redirect(url_for("checkin"))

    finally:
        _scan_lock.release()


# ---- Auto-scan backend state ----
@app.get("/autoscan/status")
def autoscan_status():
    return jsonify({"enabled": bool(AUTO_SCAN_ENABLED)})


@app.post("/autoscan/toggle")
def autoscan_toggle():
    global AUTO_SCAN_ENABLED
    AUTO_SCAN_ENABLED = not AUTO_SCAN_ENABLED
    if AUTO_SCAN_ENABLED:
        try:
            scanner_auto_start()
        except Exception:
            pass
    return jsonify({"enabled": bool(AUTO_SCAN_ENABLED)})


@app.post("/fingerprint/auto_checkin")
def fingerprint_auto_checkin():
    global _AUTO_LAST_CHECKIN_BY_CLIENT

    if not AUTO_SCAN_ENABLED:
        return jsonify({"status": "disabled"})

    if not _scan_lock.acquire(blocking=False):
        return jsonify({"status": "busy"})

    try:
        base = ensure_scanner_url()
        if not _scanner_probe(base):
            return jsonify({"status": "scanner_offline"})

        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT ft.client_id, ft.template_base64, c.name, c.surname
            FROM fingerprint_templates ft
            JOIN clients c ON c.id = ft.client_id
            WHERE c.is_active = 1
            ORDER BY c.name, c.surname
            """
        )
        templates = cur.fetchall()

        if not templates:
            conn.close()
            return jsonify({"status": "no_templates"})

        live = scanner_get_live_template(wait_ms=LIVE_WAIT_MS, poll_ms=LIVE_POLL_MS)
        if not live.get("has_data"):
            conn.close()
            return jsonify({"status": "no_match"})

        live_b64 = live.get("template_base64")
        if not live_b64:
            conn.close()
            return jsonify({"status": "scan_failed"})

        matched = None
        for t in templates:
            try:
                result = scanner_verify_two_templates(t["template_base64"], live_b64)
            except Exception:
                conn.close()
                return jsonify({"status": "scan_failed"})
            if extract_is_match(result):
                matched = t
                break

        if not matched:
            conn.close()
            return jsonify({"status": "no_match"})

        now_ts = time.time()
        cid = int(matched["client_id"])
        last_ts = float(_AUTO_LAST_CHECKIN_BY_CLIENT.get(cid, 0.0) or 0.0)
        elapsed = now_ts - last_ts

        if elapsed < AUTO_SCAN_COOLDOWN_SECONDS:
            remaining = int(AUTO_SCAN_COOLDOWN_SECONDS - elapsed + 0.999)
            conn.close()
            return jsonify(
                {"status": "cooldown", "client_name": f"{matched['name']} {matched['surname']}", "remaining": remaining}
            )

        now = datetime.now()
        week_start = get_week_start(now.date())

        cur.execute(
            """
            INSERT INTO visits (client_id, check_in_time, week_start_date)
            VALUES (?, ?, ?)
            """,
            (cid, now.isoformat(), week_start.isoformat()),
        )
        conn.commit()
        conn.close()

        _AUTO_LAST_CHECKIN_BY_CLIENT[cid] = now_ts

        return jsonify(
            {
                "status": "checked_in",
                "client_name": f"{matched['name']} {matched['surname']}",
                "time": now.strftime("%H:%M:%S"),
                "cooldown_seconds": AUTO_SCAN_COOLDOWN_SECONDS,
            }
        )
    finally:
        _scan_lock.release()


# ---- Client History ----
@app.route("/client_history", methods=["GET"])
def client_history():
    selected = request.args.get("client_id", "").strip()
    selected_client_id = int(selected) if selected.isdigit() else None

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT id, name, surname FROM clients WHERE is_active=1 ORDER BY name, surname")
    clients_list = cur.fetchall()

    cur.execute("SELECT id, name FROM supplements WHERE is_active=1 ORDER BY name")
    supplements_list = cur.fetchall()

    history = None
    client_summary = None

    if selected_client_id is not None:
        history = {"checkins": [], "payments": [], "supplement_sales": []}

        cur.execute(
            """
            SELECT id, check_in_time
            FROM visits
            WHERE client_id = ?
            ORDER BY check_in_time DESC
            LIMIT 200
            """,
            (selected_client_id,),
        )
        checkins_rows = cur.fetchall()
        history["checkins"] = [
            {"visit_id": r["id"], "date": iso_to_date_str(r["check_in_time"]), "time": iso_to_time_str(r["check_in_time"])}
            for r in checkins_rows
        ]

        cur.execute(
            """
            SELECT billing_month, created_at, amount, method
            FROM payments
            WHERE client_id = ?
              AND status = 'paid'
            ORDER BY created_at DESC
            LIMIT 200
            """,
            (selected_client_id,),
        )
        payments_rows = cur.fetchall()
        history["payments"] = [
            {"billing_month": r["billing_month"], "date": iso_to_date_str(r["created_at"]), "amount": float(r["amount"] or 0.0), "method": r["method"] or ""}
            for r in payments_rows
        ]

        cur.execute(
            """
            SELECT
                ss.id,
                ss.sale_date,
                ss.supplement_id,
                s.name AS item_name,
                ss.quantity,
                ss.price_each
            FROM supplement_sales ss
            JOIN supplements s ON s.id = ss.supplement_id
            WHERE ss.client_id = ?
            ORDER BY ss.sale_date DESC
            LIMIT 200
            """,
            (selected_client_id,),
        )
        sales_rows = cur.fetchall()
        history["supplement_sales"] = [
            {
                "sale_id": r["id"],
                "date": iso_to_date_str(r["sale_date"]),
                "supplement_id": int(r["supplement_id"]),
                "item": r["item_name"],
                "qty": int(r["quantity"] or 0),
                "price_each": float(r["price_each"] or 0.0),
            }
            for r in sales_rows
        ]

        today = date.today()
        month_start, month_end = get_month_start_and_end(today)
        billing_month = get_current_billing_month_str()
        totals = get_client_totals_for_period(selected_client_id, month_start.isoformat(), month_end.isoformat(), billing_month=billing_month)

        cur.execute("SELECT id, name, surname, price_per_day FROM clients WHERE id=? AND is_active=1", (selected_client_id,))
        c = cur.fetchone()
        if c:
            client_summary = {
                "client_id": c["id"],
                "name": c["name"],
                "surname": c["surname"],
                "month_label": billing_month,
                "visit_count": totals["visit_count"],
                "price_per_day": totals["price_per_day"],
                "gym_total": totals["gym_total"],
                "supplements_total": totals["supplements_total"],
                "grand_total": totals["grand_total"],
                "paid_total": totals["paid_total"],
                "amount_due": totals["balance_due"],
            }

    conn.close()

    return render_template(
        "client_history.html",
        clients=clients_list,
        supplements=supplements_list,
        selected_client_id=selected_client_id,
        history=history,
        client_summary=client_summary,
    )


@app.post("/visits/update/<int:visit_id>")
def update_visit(visit_id: int):
    client_id = (request.form.get("client_id") or "").strip()
    redirect_client_id = int(client_id) if client_id.isdigit() else None

    visit_date = (request.form.get("visit_date") or "").strip()
    visit_time = (request.form.get("visit_time") or "").strip()

    if not visit_date or not visit_time:
        flash("Please provide a valid date and time.", "danger")
        return redirect(url_for("client_history", client_id=redirect_client_id))

    try:
        dt = datetime.fromisoformat(f"{visit_date}T{visit_time}:00")
    except ValueError:
        flash("Invalid date/time format.", "danger")
        return redirect(url_for("client_history", client_id=redirect_client_id))

    week_start = get_week_start(dt.date())

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT client_id FROM visits WHERE id = ?", (visit_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        flash("Visit not found.", "warning")
        return redirect(url_for("client_history", client_id=redirect_client_id))

    owner_client_id = int(row["client_id"])

    cur.execute(
        """
        UPDATE visits
        SET check_in_time = ?, week_start_date = ?
        WHERE id = ?
        """,
        (dt.isoformat(timespec="seconds"), week_start.isoformat(), visit_id),
    )

    conn.commit()
    conn.close()

    flash("Visit updated.", "success")
    return redirect(url_for("client_history", client_id=owner_client_id))


@app.post("/visits/delete/<int:visit_id>")
def delete_visit(visit_id: int):
    client_id = request.form.get("client_id", "").strip()
    redirect_client_id = client_id if client_id.isdigit() else ""

    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM visits WHERE id = ?", (visit_id,))
    deleted = cur.rowcount
    conn.commit()
    conn.close()

    flash("Visit deleted." if deleted else "Visit not found.", "info")
    return redirect(url_for("client_history", client_id=redirect_client_id))


@app.post("/visits/add_manual/<int:client_id>")
def add_manual_visit(client_id: int):
    visit_date = (request.form.get("visit_date") or "").strip()
    visit_time = (request.form.get("visit_time") or "12:00").strip()
    count_str = (request.form.get("count") or "1").strip()

    if not visit_date:
        flash("Please select a date to add a visit.", "error")
        return redirect(url_for("client_history", client_id=client_id))

    try:
        count = max(1, int(count_str))
    except ValueError:
        count = 1

    try:
        dt = datetime.fromisoformat(f"{visit_date}T{visit_time}:00")
    except ValueError:
        flash("Invalid date/time format.", "error")
        return redirect(url_for("client_history", client_id=client_id))

    week_start = get_week_start(dt.date())

    conn = get_db()
    cur = conn.cursor()
    for _ in range(count):
        cur.execute(
            """
            INSERT INTO visits (client_id, check_in_time, week_start_date)
            VALUES (?, ?, ?)
            """,
            (client_id, dt.isoformat(timespec="seconds"), week_start.isoformat()),
        )
    conn.commit()
    conn.close()

    flash(f"Added {count} historical visit(s) for {visit_date}.", "success")
    return redirect(url_for("client_history", client_id=client_id))


@app.post("/visits/purge_recent/<int:client_id>")
def purge_recent_visits(client_id: int):
    minutes_str = (request.form.get("minutes") or "5").strip()
    try:
        minutes = int(minutes_str)
    except ValueError:
        minutes = 5
    minutes = max(1, minutes)

    cutoff = (datetime.now() - timedelta(minutes=minutes)).isoformat()

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        DELETE FROM visits
        WHERE client_id = ?
          AND check_in_time >= ?
        """,
        (client_id, cutoff),
    )
    deleted = cur.rowcount
    conn.commit()
    conn.close()

    flash(f"Purged {deleted} visit(s) from the last {minutes} minute(s).", "warning")
    return redirect(url_for("client_history", client_id=client_id))


@app.post("/clients/toggle_exclude_email/<int:client_id>")
def toggle_exclude_email(client_id: int):
    month = (request.form.get("month") or "").strip()

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        UPDATE clients
        SET exclude_from_emails = CASE
            WHEN COALESCE(exclude_from_emails, 0) = 1 THEN 0
            ELSE 1
        END
        WHERE id = ? AND is_active = 1
        """,
        (client_id,),
    )
    conn.commit()

    cur.execute("SELECT exclude_from_emails FROM clients WHERE id = ?", (client_id,))
    row = cur.fetchone()
    conn.close()

    new_val = int(row["exclude_from_emails"] or 0) if row else 0
    if new_val == 1:
        flash("Client set to INACTIVE for emails (excluded from statements).", "warning")
    else:
        flash("Client set to ACTIVE for emails (will receive statements).", "success")

    if month:
        return redirect(url_for("report", month=month))
    return redirect(url_for("report"))


@app.post("/clients/set_all_email_status")
def set_all_email_status():
    """
    Sets all ACTIVE clients to either:
      - include in emails (exclude_from_emails = 0)
      - exclude from emails (exclude_from_emails = 1)
    Then user can toggle individual clients after.
    """
    mode = (request.form.get("mode") or "").strip().lower()   # "active" or "inactive"
    month = (request.form.get("month") or "").strip()

    if mode not in ("active", "inactive"):
        flash("Invalid mode for bulk email status.", "danger")
        return redirect(url_for("report", month=month) if month else url_for("report"))

    new_val = 0 if mode == "active" else 1  # active = receive emails, inactive = excluded

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE clients
        SET exclude_from_emails = ?
        WHERE is_active = 1
        """,
        (new_val,),
    )
    conn.commit()
    conn.close()

    flash(
        "All clients set to ACTIVE for emails." if new_val == 0
        else "All clients set to INACTIVE for emails (excluded).",
        "success",
    )
    return redirect(url_for("report", month=month) if month else url_for("report"))


@app.post("/supplement_sales/update/<int:sale_id>")
def update_sale(sale_id: int):
    client_id_str = (request.form.get("client_id") or "").strip()
    client_id = int(client_id_str) if client_id_str.isdigit() else None

    sale_date = (request.form.get("sale_date") or "").strip()  # YYYY-MM-DD
    supplement_id_str = (request.form.get("supplement_id") or "").strip()
    quantity_str = (request.form.get("quantity") or "").strip()
    price_each_str = (request.form.get("price_each") or "").strip()

    if not client_id:
        flash("Missing client id.", "danger")
        return redirect(url_for("client_history"))

    if not (sale_date and supplement_id_str.isdigit() and quantity_str.isdigit()):
        flash("Please fill in all sale fields correctly.", "danger")
        return redirect(url_for("client_history", client_id=client_id))

    supplement_id = int(supplement_id_str)
    new_qty = int(quantity_str)

    try:
        new_price_each = float(price_each_str)
    except ValueError:
        new_price_each = 0.0

    if new_qty < 1:
        flash("Quantity must be at least 1.", "danger")
        return redirect(url_for("client_history", client_id=client_id))

    if new_price_each < 0:
        flash("Price cannot be negative.", "danger")
        return redirect(url_for("client_history", client_id=client_id))

    conn = get_db()
    cur = conn.cursor()

    try:
        # Get old sale (so we can reverse stock)
        cur.execute(
            "SELECT supplement_id, quantity FROM supplement_sales WHERE id = ?",
            (sale_id,),
        )
        old = cur.fetchone()
        if not old:
            conn.close()
            flash("Sale not found.", "warning")
            return redirect(url_for("client_history", client_id=client_id))

        old_supplement_id = int(old["supplement_id"])
        old_qty = int(old["quantity"])

        # Refund old stock
        cur.execute(
            "UPDATE supplements SET stock_qty = stock_qty + ? WHERE id = ?",
            (old_qty, old_supplement_id),
        )

        # Deduct new stock
        cur.execute(
            "SELECT stock_qty FROM supplements WHERE id = ? AND is_active = 1",
            (supplement_id,),
        )
        sup = cur.fetchone()
        if not sup:
            conn.rollback()
            conn.close()
            flash("Supplement not found.", "danger")
            return redirect(url_for("client_history", client_id=client_id))

        available = int(sup["stock_qty"] or 0)
        if available < new_qty:
            conn.rollback()
            conn.close()
            flash("Not enough stock for the new quantity.", "danger")
            return redirect(url_for("client_history", client_id=client_id))

        cur.execute(
            "UPDATE supplements SET stock_qty = stock_qty - ? WHERE id = ?",
            (new_qty, supplement_id),
        )

        # Update sale row
        cur.execute(
            """
            UPDATE supplement_sales
            SET sale_date = ?, supplement_id = ?, quantity = ?, price_each = ?
            WHERE id = ?
            """,
            (sale_date, supplement_id, new_qty, new_price_each, sale_id),
        )

        conn.commit()
        conn.close()

        try:
            check_low_stock_job()
        except Exception as e:
            print(f"[SALE] Error checking low stock after update: {e}")

        flash("Supplement sale updated.", "success")
        return redirect(url_for("client_history", client_id=client_id))

    except Exception as e:
        conn.rollback()
        conn.close()
        flash(f"Failed to update sale: {e}", "danger")
        return redirect(url_for("client_history", client_id=client_id))


@app.post("/supplement_sales/delete/<int:sale_id>")
def delete_supplement_sale(sale_id: int):
    client_id_str = (request.form.get("client_id") or "").strip()
    client_id = int(client_id_str) if client_id_str.isdigit() else None

    if not client_id:
        flash("Missing client id.", "danger")
        return redirect(url_for("client_history"))

    conn = get_db()
    cur = conn.cursor()

    try:
        cur.execute("SELECT supplement_id, quantity FROM supplement_sales WHERE id = ?", (sale_id,))
        row = cur.fetchone()
        if not row:
            conn.close()
            flash("Sale not found.", "warning")
            return redirect(url_for("client_history", client_id=client_id))

        supplement_id = int(row["supplement_id"])
        qty = int(row["quantity"])

        # Refund stock
        cur.execute(
            "UPDATE supplements SET stock_qty = stock_qty + ? WHERE id = ?",
            (qty, supplement_id),
        )

        # Delete sale
        cur.execute("DELETE FROM supplement_sales WHERE id = ?", (sale_id,))

        conn.commit()
        conn.close()

        try:
            check_low_stock_job()
        except Exception as e:
            print(f"[SALE] Error checking low stock after delete: {e}")

        flash("Supplement sale deleted (stock refunded).", "success")
        return redirect(url_for("client_history", client_id=client_id))

    except Exception as e:
        conn.rollback()
        conn.close()
        flash(f"Failed to delete sale: {e}", "danger")
        return redirect(url_for("client_history", client_id=client_id))


# ---- Supplements ----
@app.route("/supplements", methods=["GET", "POST"])
def supplements():
    conn = get_db()
    cur = conn.cursor()

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        price = request.form.get("price", "0").strip()
        stock_qty = request.form.get("stock_qty", "0").strip()
        low_stock = request.form.get("low_stock_threshold", "0").strip()

        if not name:
            flash("Supplement name is required.")
        else:
            try:
                p = float(price)
            except ValueError:
                p = 0.0
            try:
                qty = int(stock_qty)
            except ValueError:
                qty = 0
            try:
                low = int(low_stock)
            except ValueError:
                low = 0

            cur.execute(
                """
                INSERT INTO supplements (name, price, stock_qty, low_stock_threshold)
                VALUES (?, ?, ?, ?)
                """,
                (name, p, qty, low),
            )
            conn.commit()
            flash("Supplement added.")

        conn.close()
        return redirect(url_for("supplements"))

    cur.execute(
        """
        SELECT id, name, price, stock_qty, low_stock_threshold
        FROM supplements
        WHERE is_active = 1
        ORDER BY name
        """
    )
    supplements_list = cur.fetchall()

    cur.execute(
        """
        SELECT s.name, SUM(ss.quantity) AS total_qty
        FROM supplement_sales ss
        JOIN supplements s ON s.id = ss.supplement_id
        GROUP BY s.id, s.name
        ORDER BY total_qty DESC
        """
    )
    selling_stats = cur.fetchall()

    cur.execute(
        """
        SELECT id, name, surname
        FROM clients
        WHERE is_active = 1
        ORDER BY name, surname
        """
    )
    clients_list = cur.fetchall()

    conn.close()

    return render_template(
        "supplements.html",
        supplements=supplements_list,
        selling_stats=selling_stats,
        clients=clients_list,
    )


@app.route("/supplements/edit/<int:supplement_id>", methods=["POST"])
def edit_supplement(supplement_id: int):
    name = request.form.get("name", "").strip()
    try:
        price = float(request.form.get("price", "0") or 0)
    except ValueError:
        price = 0.0
    try:
        stock_qty = int(request.form.get("stock_qty", "0") or 0)
    except ValueError:
        stock_qty = 0
    try:
        low_stock = int(request.form.get("low_stock_threshold", "0") or 0)
    except ValueError:
        low_stock = 0

    if not name:
        flash("Supplement name is required.")
        return redirect(url_for("supplements"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE supplements
        SET name=?, price=?, stock_qty=?, low_stock_threshold=?
        WHERE id=? AND is_active=1
        """,
        (name, price, stock_qty, low_stock, supplement_id),
    )
    conn.commit()
    conn.close()
    flash("Supplement updated.")
    return redirect(url_for("supplements"))


@app.route("/supplements/delete/<int:supplement_id>", methods=["POST"])
def delete_supplement(supplement_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE supplements SET is_active=0 WHERE id=?", (supplement_id,))
    conn.commit()
    conn.close()
    flash("Supplement removed (archived).")
    return redirect(url_for("supplements"))


def send_low_stock_email(low_items: list) -> None:
    """Sends a low-stock alert email to the owner when supplement stock drops at or below threshold."""
    if not low_items:
        return

    today_str = date.today().strftime("%Y-%m-%d")
    email_key = f"low_stock_{today_str}"

    if _email_already_sent("low_stock", email_key, client_id=None, recipient=OWNER_EMAIL):
        print(f"[EMAIL] Low stock alert already sent today ({today_str}). Skipping.")
        return

    subject = f"{GYM_NAME} - Low Stock Alert ({today_str})"

    rows_html = ""
    for item in low_items:
        rows_html += (
            f"<tr>"
            f"<td>{item['name']}</td>"
            f"<td style='text-align:center;'>{item['stock_qty']}</td>"
            f"<td style='text-align:center;'>{item['low_stock_threshold']}</td>"
            f"</tr>"
        )

    html_body = f"""
    <html><body>
      <h2>{GYM_NAME} - Low Stock Alert</h2>
      <p>The following supplements are at or below their low-stock threshold as of {today_str}:</p>
      <table border="1" cellpadding="6" cellspacing="0" style="border-collapse:collapse;">
        <thead>
          <tr><th>Supplement</th><th>Current Stock</th><th>Alert Threshold</th></tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
      <p>Please restock soon.</p>
    </body></html>
    """

    msg = MIMEText(html_body, "html")
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = OWNER_EMAIL

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, [OWNER_EMAIL], msg.as_string())

    _log_email_sent("low_stock", email_key, client_id=None, recipient=OWNER_EMAIL)
    print(f"[EMAIL] Low stock alert sent to {OWNER_EMAIL}.")


def check_low_stock_job():
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT name, stock_qty, low_stock_threshold
        FROM supplements
        WHERE is_active = 1
          AND low_stock_threshold > 0
          AND stock_qty <= low_stock_threshold
        """
    )
    rows = cur.fetchall()
    conn.close()

    low_items = [{"name": r["name"], "stock_qty": r["stock_qty"], "low_stock_threshold": r["low_stock_threshold"]} for r in rows]
    if low_items:
        try:
            send_low_stock_email(low_items)
        except Exception as e:
            print(f"[JOB] Low stock email error: {e}")


@app.route("/supplements/sell", methods=["POST"])
def sell_supplement():
    client_id = request.form.get("client_id")
    supplement_id = request.form.get("supplement_id")
    quantity = request.form.get("quantity", "1")

    try:
        qty = int(quantity)
    except ValueError:
        qty = 1

    if not client_id or not supplement_id or qty <= 0:
        flash("Please select client, supplement and valid quantity.")
        return redirect(url_for("supplements"))

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT price, stock_qty
        FROM supplements
        WHERE id = ? AND is_active = 1
        """,
        (supplement_id,),
    )
    sup = cur.fetchone()
    if not sup:
        conn.close()
        flash("Supplement not found.")
        return redirect(url_for("supplements"))

    if sup["stock_qty"] < qty:
        conn.close()
        flash("Not enough stock.")
        return redirect(url_for("supplements"))

    price_each = sup["price"] or 0.0
    now = datetime.now().isoformat()

    cur.execute(
        """
        INSERT INTO supplement_sales (client_id, supplement_id, quantity, price_each, sale_date)
        VALUES (?, ?, ?, ?, ?)
        """,
        (client_id, supplement_id, qty, price_each, now),
    )

    cur.execute(
        """
        UPDATE supplements
        SET stock_qty = stock_qty - ?
        WHERE id = ?
        """,
        (qty, supplement_id),
    )

    conn.commit()
    conn.close()

    try:
        check_low_stock_job()
    except Exception as e:
        print(f"[SELL] Error checking low stock after sale: {e}")

    flash("Supplement sale recorded.")
    return redirect(url_for("supplements"))


# ---- Report ----
@app.route("/report")
def report():
    selected_month = _parse_billing_month(request.args.get("month"))
    prev_month = _shift_month(selected_month, -1)
    next_month = _shift_month(selected_month, +1)

    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)
    billing_month = selected_month

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            c.email,
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.exclude_from_emails, 0) AS exclude_from_emails,
            COALESCE(c.billing_type, 'per_session') AS billing_type,

            COALESCE(v.visit_count, 0) AS visit_count,
            COALESCE(s.supplements_total, 0) AS supplements_total
        FROM clients c
        LEFT JOIN (
            SELECT client_id, COUNT(*) AS visit_count
            FROM visits
            WHERE date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) v ON v.client_id = c.id
        LEFT JOIN (
            SELECT client_id, SUM(quantity * price_each) AS supplements_total
            FROM supplement_sales
            WHERE date(substr(sale_date, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) s ON s.client_id = c.id
        WHERE c.is_active = 1
        ORDER BY c.name, c.surname
        """,
        (month_start_str, month_end_str, month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    report_data = []
    for r in rows:
        visit_count = r["visit_count"] or 0
        price_per_day = r["price_per_day"] or 0.0
        supplements_total = r["supplements_total"] or 0.0
        billing_type = r["billing_type"] or "per_session"
        if billing_type == "monthly":
            session_total = price_per_day if visit_count > 0 else 0.0
        else:
            session_total = visit_count * price_per_day
        grand_total = session_total + supplements_total
        paid = month_is_paid(r["id"], billing_month)

        report_data.append(
            {
                "client_id": r["id"],
                "name": r["name"],
                "surname": r["surname"],
                "email": r["email"] or "",
                "price_per_day": price_per_day,
                "billing_type": billing_type,
                "exclude_from_emails": int(r["exclude_from_emails"] or 0),
                "visit_count": visit_count,
                "session_total": session_total,
                "supplements_total": supplements_total,
                "grand_total": grand_total,
                "total_due": grand_total,
                "is_paid": paid,
            }
        )

    return render_template(
        "report.html",
        billing_month=selected_month,
        prev_month=prev_month,
        next_month=next_month,
        report_data=report_data,
    )


@app.get("/report/csv")
def report_csv():
    import csv, io
    from flask import Response
    selected_month = _parse_billing_month(request.args.get("month"))
    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)
    billing_month = selected_month

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COALESCE(v.visit_count, 0) AS visit_count,
            COALESCE(s.supplements_total, 0) AS supplements_total
        FROM clients c
        LEFT JOIN (
            SELECT client_id, COUNT(*) AS visit_count
            FROM visits WHERE date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) v ON v.client_id = c.id
        LEFT JOIN (
            SELECT client_id, SUM(quantity * price_each) AS supplements_total
            FROM supplement_sales WHERE date(substr(sale_date, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) s ON s.client_id = c.id
        WHERE c.is_active = 1
        ORDER BY c.name, c.surname
        """,
        (month_start_str, month_end_str, month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Name", "Surname", "Billing", "Visits", "Rate (R)", "Gym Total (R)", "Supplements (R)", "Grand Total (R)", "Status"])
    for r in rows:
        visit_count = r["visit_count"] or 0
        price_per_day = r["price_per_day"] or 0.0
        billing_type = r["billing_type"] or "per_session"
        supplements_total = r["supplements_total"] or 0.0
        if billing_type == "monthly":
            session_total = price_per_day if visit_count > 0 else 0.0
        else:
            session_total = visit_count * price_per_day
        grand_total = session_total + supplements_total
        paid = month_is_paid(r["id"], billing_month)
        status = "Paid" if paid else ("Due" if grand_total > 0 else "No activity")
        writer.writerow([
            r["name"], r["surname"],
            "Monthly" if billing_type == "monthly" else "Per Session",
            visit_count, f"{price_per_day:.2f}",
            f"{session_total:.2f}", f"{supplements_total:.2f}",
            f"{grand_total:.2f}", status,
        ])

    out.seek(0)
    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=report_{selected_month}.csv"},
    )


# ---- Payments ----
@app.route("/payments", methods=["GET", "POST"])
def payments():
    selected_month = _parse_billing_month(request.args.get("month"))
    prev_month = _shift_month(selected_month, -1)
    next_month = _shift_month(selected_month, +1)

    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)

    conn = get_db()
    cur = conn.cursor()

    if request.method == "POST":
        client_id = request.form.get("client_id")
        amount = request.form.get("amount", "0")
        method = request.form.get("method", "EFT")
        date_str = (request.form.get("date") or "").strip()
        billing_month = _parse_billing_month(request.form.get("billing_month"))

        try:
            amt = float(amount)
        except ValueError:
            amt = 0.0

        created_at = datetime.now().isoformat()
        if date_str:
            created_at = f"{date_str}T00:00:00"

        cur.execute(
            """
            INSERT INTO payments (client_id, billing_month, amount, method, status, created_at)
            VALUES (?, ?, ?, ?, 'paid', ?)
            """,
            (client_id, billing_month, amt, method, created_at),
        )
        conn.commit()
        conn.close()
        flash(f"Payment recorded as paid for {billing_month}.")
        return redirect(url_for("payments", month=billing_month))

    show_all = (request.args.get("show_all", "0") == "1")

    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,

            COALESCE((
                SELECT COUNT(*)
                FROM visits v
                WHERE v.client_id = c.id
                  AND date(substr(v.check_in_time, 1, 10)) BETWEEN ? AND ?
            ), 0) AS visit_count,

            COALESCE((
                SELECT SUM(ss.quantity * ss.price_each)
                FROM supplement_sales ss
                WHERE ss.client_id = c.id
                  AND date(substr(ss.sale_date, 1, 10)) BETWEEN ? AND ?
            ), 0) AS supplements_total,

            COALESCE((
                SELECT SUM(p.amount)
                FROM payments p
                WHERE p.client_id = c.id
                  AND p.billing_month = ?
                  AND p.status = 'paid'
            ), 0) AS total_paid,

            (
                SELECT p.created_at
                FROM payments p
                WHERE p.client_id = c.id
                  AND p.billing_month = ?
                  AND p.status = 'paid'
                ORDER BY p.created_at DESC
                LIMIT 1
            ) AS last_paid_date,

            (
                SELECT p.method
                FROM payments p
                WHERE p.client_id = c.id
                  AND p.billing_month = ?
                  AND p.status = 'paid'
                ORDER BY p.created_at DESC
                LIMIT 1
            ) AS last_paid_method

        FROM clients c
        WHERE c.is_active = 1
        ORDER BY c.name, c.surname
        """,
        (
            month_start_str, month_end_str,
            month_start_str, month_end_str,
            selected_month,
            selected_month,
            selected_month,
        ),
    )
    rows = cur.fetchall()
    conn.close()

    today_day = date.today().day
    result = []
    for r in rows:
        visit_count = int(r["visit_count"] or 0)
        price_per_day = float(r["price_per_day"] or 0.0)
        billing_type = r["billing_type"] or "per_session"
        if billing_type == "monthly":
            gym_total = price_per_day if visit_count > 0 else 0.0
        else:
            gym_total = visit_count * price_per_day
        supplements_total = float(r["supplements_total"] or 0.0)
        grand_total = gym_total + supplements_total
        paid = float(r["total_paid"] or 0.0)

        amount_due = max(0.0, grand_total - paid)
        has_activity = visit_count > 0 or paid > 0
        if not show_all and not has_activity:
            continue

        status = "PAID" if amount_due <= 0.00001 and grand_total > 0 else ("DUE" if grand_total > 0 else "—")

        result.append(
            {
                "id": r["id"],
                "name": r["name"],
                "surname": r["surname"],
                "amount_due": amount_due,
                "paid": paid,
                "method": r["last_paid_method"] or "—",
                "last_paid_date": iso_to_date_str(r["last_paid_date"]) if r["last_paid_date"] else "—",
                "status": status,
            }
        )

    return render_template(
        "payments.html",
        billing_month=selected_month,
        prev_month=prev_month,
        next_month=next_month,
        clients=result,
        today_day=today_day,
        show_all=show_all,
    )


# FIX: Scheduler MUST NOT call this route (flash/redirect needs request context)
@app.route("/scan_payment_emails")
def scan_payment_emails_gmail():
    try:
        processed, matched = scan_payment_emails_and_mark_paid(
            upload_dir=UPLOAD_FOLDER,
            load_active_clients_for_matching_fn=_load_active_clients_for_matching,
            month_is_paid_fn=month_is_paid,
            mark_client_paid_fn=_mark_client_paid,
            days_back=PAYMENT_SCAN_DAYS,
            processed_label=GMAIL_PROCESSED_LABEL,
        )
        flash(f"Scanned {processed} email(s). Payments matched to {matched} client(s).")
    except Exception as e:
        flash(f"Error scanning payment emails: {e}")
    return redirect(url_for("payments"))


def payment_scanner_job():
    """Pure background job (no flash/redirect)."""
    try:
        processed, matched = scan_payment_emails_and_mark_paid(
            upload_dir=UPLOAD_FOLDER,
            load_active_clients_for_matching_fn=_load_active_clients_for_matching,
            month_is_paid_fn=month_is_paid,
            mark_client_paid_fn=_mark_client_paid,
            days_back=PAYMENT_SCAN_DAYS,
            processed_label=GMAIL_PROCESSED_LABEL,
        )
        print(f"[JOB] Payment scanner: processed={processed}, matched={matched}")
    except Exception as e:
        print(f"[JOB] Payment scanner error: {e}")


# ---- Manual emails ----
@app.route("/send_report")
def send_report():
    selected_month = _parse_billing_month(request.args.get("month"))
    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)
    month_label = selected_month
    billing_month = selected_month

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            c.price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COUNT(DISTINCT v.id) AS visit_count,
            COALESCE(SUM(ss.quantity * ss.price_each), 0) AS supplements_total
        FROM clients c
        LEFT JOIN visits v
            ON c.id = v.client_id
           AND date(substr(v.check_in_time, 1, 10)) BETWEEN ? AND ?
        LEFT JOIN supplement_sales ss
            ON c.id = ss.client_id
           AND date(substr(ss.sale_date, 1, 10)) BETWEEN ? AND ?
        WHERE c.is_active = 1
        GROUP BY c.id, c.name, c.surname, c.price_per_day, c.billing_type
        ORDER BY c.name, c.surname
        """,
        (month_start_str, month_end_str, month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    report_data = []
    for r in rows:
        visit_count = r["visit_count"] or 0
        price_per_day = r["price_per_day"] or 0.0
        supplements_total = r["supplements_total"] or 0.0
        billing_type = r["billing_type"] or "per_session"
        if billing_type == "monthly":
            session_total = price_per_day if visit_count > 0 else 0.0
        else:
            session_total = visit_count * price_per_day
        grand_total = session_total + supplements_total
        paid = month_is_paid(r["id"], billing_month)

        report_data.append(
            {
                "client_id": r["id"],
                "name": r["name"],
                "surname": r["surname"],
                "price_per_day": price_per_day,
                "billing_type": billing_type,
                "visit_count": visit_count,
                "session_total": session_total,
                "supplements_total": supplements_total,
                "grand_total": grand_total,
                "is_paid": paid,
            }
        )

    try:
        already = _email_already_sent("monthly_report", month_label, client_id=None, recipient=OWNER_EMAIL)
        send_owner_monthly_report_via_email(month_label, report_data)
        if already:
            flash(f"Monthly report for {month_label} was already sent. Not resent. Use Force Resend if needed.", "info")
        else:
            flash(f"Monthly report emailed to owner for {month_label}.", "success")
    except Exception as e:
        flash(f"Error sending report email: {e}", "danger")

    return redirect(url_for("report", month=selected_month))


@app.route("/send_monthly_statements")
def send_monthly_statements():
    selected_month = _parse_billing_month(request.args.get("month"))
    force = (request.args.get("force", "0") == "1")

    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)
    billing_month = selected_month

    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            c.email,
            COALESCE(c.price_per_day, 0) AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COALESCE(c.exclude_from_emails, 0) AS exclude_from_emails,
            COALESCE(v.visit_count, 0) AS visit_count
        FROM clients c
        LEFT JOIN (
            SELECT client_id, COUNT(*) AS visit_count
            FROM visits
            WHERE date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) v ON v.client_id = c.id
        WHERE c.is_active = 1
        ORDER BY c.name, c.surname
        """,
        (month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    sent = 0
    skipped_no_visits = 0
    skipped_excluded = 0
    skipped_no_email = 0
    skipped_already_sent = 0
    failed = 0

    for client in rows:
        try:
            visit_count = int(client["visit_count"] or 0)

            # Skip clients with no visits this month (applies to both billing types)
            if visit_count == 0:
                skipped_no_visits += 1
                continue

            if int(client["exclude_from_emails"] or 0) == 1:
                skipped_excluded += 1
                continue

            if not (client["email"] or "").strip():
                skipped_no_email += 1
                continue

            # When not forcing, skip if already sent for this month
            if not force and _email_already_sent(
                "monthly_statement",
                billing_month,
                client_id=int(client["id"]),
                recipient=client["email"],
            ):
                skipped_already_sent += 1
                continue

            billing_type = client["billing_type"] or "per_session"
            price_per_day = float(client["price_per_day"] or 0.0)
            if billing_type == "monthly":
                gym_total = price_per_day
            else:
                gym_total = visit_count * price_per_day
            supp_rows, supp_total = get_client_supplements_for_period(
                client["id"], month_start_str, month_end_str
            )
            grand_total = gym_total + supp_total

            send_monthly_statement_email(
                client,
                billing_month=billing_month,
                month_start_str=month_start_str,
                month_end_str=month_end_str,
                visit_count=visit_count,
                gym_total=gym_total,
                supplement_rows=supp_rows,
                supplement_total=supp_total,
                grand_total=grand_total,
                force=force,
            )

            sent += 1

        except Exception as e:
            failed += 1
            print(f"[EMAIL] Failed for client {client.get('id')}: {e}")

    skipped_total = skipped_no_visits + skipped_excluded + skipped_no_email + skipped_already_sent
    details = (
        f"Month: {billing_month} | Sent: {sent} | "
        f"Skipped: {skipped_total} "
        f"(no visits: {skipped_no_visits}, excluded: {skipped_excluded}, "
        f"no email: {skipped_no_email}, already sent: {skipped_already_sent}) | "
        f"Failed: {failed}"
        + (" | Force mode ON" if force else "")
    )
    flash(details, "success" if failed == 0 else "warning")
    return redirect(url_for("report", month=billing_month))


@app.post("/send_statement/<int:client_id>")
def send_statement_single(client_id: int):
    """Force-send a monthly statement to one specific client, ignoring the already-sent log."""
    billing_month = _parse_billing_month(request.args.get("month"))
    month_start_str, month_end_str = _month_start_end_from_billing_month(billing_month)

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id, c.name, c.surname, c.email,
            COALESCE(c.price_per_day, 0)          AS price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COALESCE(v.visit_count, 0)             AS visit_count
        FROM clients c
        LEFT JOIN (
            SELECT client_id, COUNT(*) AS visit_count
            FROM visits
            WHERE date(substr(check_in_time, 1, 10)) BETWEEN ? AND ?
            GROUP BY client_id
        ) v ON v.client_id = c.id
        WHERE c.id = ? AND c.is_active = 1
        """,
        (month_start_str, month_end_str, client_id),
    )
    client = cur.fetchone()
    conn.close()

    if not client:
        flash("Client not found.", "danger")
        return redirect(url_for("report", month=billing_month))

    name = f"{client['name']} {client['surname']}"

    if not (client["email"] or "").strip():
        flash(f"{name} has no email address on file — cannot send.", "warning")
        return redirect(url_for("report", month=billing_month))

    try:
        billing_type  = client["billing_type"] or "per_session"
        price_per_day = float(client["price_per_day"] or 0.0)
        visit_count   = int(client["visit_count"] or 0)

        if billing_type == "monthly":
            gym_total = price_per_day if visit_count > 0 else 0.0
        else:
            gym_total = visit_count * price_per_day

        supp_rows, supp_total = get_client_supplements_for_period(
            client["id"], month_start_str, month_end_str
        )
        grand_total = gym_total + supp_total

        send_monthly_statement_email(
            client,
            billing_month=billing_month,
            month_start_str=month_start_str,
            month_end_str=month_end_str,
            visit_count=visit_count,
            gym_total=gym_total,
            supplement_rows=supp_rows,
            supplement_total=supp_total,
            grand_total=grand_total,
            force=True,
        )
        flash(f"Statement force-sent to {name} ({client['email']}) for {billing_month}.", "success")
    except Exception as e:
        flash(f"Failed to send statement to {name}: {e}", "danger")

    return redirect(url_for("report", month=billing_month))


@app.route("/payments/upload_proof/<int:client_id>", methods=["POST"])
def upload_payment_proof(client_id: int):
    file = request.files.get("proof")
    if not file or file.filename.strip() == "":
        flash("Please upload an EFT proof image.")
        return redirect(url_for("payments"))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name, surname FROM clients WHERE id=? AND is_active=1", (client_id,))
    client = cur.fetchone()
    conn.close()

    if not client:
        flash("Client not found.")
        return redirect(url_for("payments"))

    safe_original = re.sub(r"[^a-zA-Z0-9._-]", "_", file.filename)
    filename = f"eft_client_{client_id}_{int(datetime.now().timestamp())}_{safe_original}"
    safe_path = os.path.join(UPLOAD_FOLDER, filename)
    file.save(safe_path)

    try:
        text = ocr_image_to_text(safe_path)
    except Exception as e:
        flash(f"OCR failed: {e}")
        return redirect(url_for("payments"))

    if not text_contains_name_surname(text, client["name"], client["surname"]):
        flash("Proof rejected: Name + Surname not detected clearly in the screenshot.", "warning")
        return redirect(url_for("payments"))

    amount = extract_amount(text)
    if amount is None:
        flash("Proof rejected: Could not detect payment amount in the screenshot.", "warning")
        return redirect(url_for("payments"))

    # Use the billing month from the query string (the month being viewed), NOT always the current month.
    billing_month = _parse_billing_month(request.args.get("month"))
    if month_is_paid(client_id, billing_month):
        flash(f"This client is already marked as PAID for {billing_month}.", "info")
        return redirect(url_for("payments", month=billing_month))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO payments (client_id, billing_month, amount, method, status, created_at)
        VALUES (?, ?, ?, ?, 'paid', ?)
        """,
        (client_id, billing_month, float(amount), "EFT-proof-OCR", datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()

    flash(f"Payment marked as PAID for {billing_month} via OCR proof. Amount detected: R{amount:.2f}", "success")
    return redirect(url_for("payments", month=billing_month))


# ---------------- SCHEDULER JOBS ----------------

def backup_database() -> None:
    """Daily backup: copies gym.db into backups/ with a timestamp. Keeps last 30 files."""
    import shutil, glob
    backup_dir = os.path.join(os.path.dirname(__file__), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
    dest = os.path.join(backup_dir, f"gym_{stamp}.db")
    try:
        shutil.copy2(DB_PATH, dest)
        print(f"[BACKUP] Database backed up to {dest}")
    except Exception as e:
        print(f"[BACKUP] Backup failed: {e}")
        return
    existing = sorted(glob.glob(os.path.join(backup_dir, "gym_*.db")))
    while len(existing) > 30:
        try:
            os.remove(existing.pop(0))
        except Exception:
            pass


def send_monthly_statements_job():
    """
    Scheduled job: sends statements for the current month on the last day @ 20:30.
    Rules:
      - Only sends to clients who had at least 1 visit this month.
      - Skips clients marked exclude_from_emails.
      - Skips clients with no email address.
      - Never resends if already sent (email_log deduplication).
      - Also sends the owner's full monthly report.
    """
    print("[JOB] Running monthly statements job...")

    today = date.today()
    month_start, month_end = get_month_start_and_end(today)
    month_start_str = month_start.isoformat()
    month_end_str = month_end.isoformat()
    billing_month = get_current_billing_month_str()
    month_label = billing_month

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            c.email,
            c.price_per_day,
            COALESCE(c.billing_type, 'per_session') AS billing_type,
            COALESCE(c.exclude_from_emails, 0) AS exclude_from_emails,
            COUNT(DISTINCT v.id) AS visit_count
        FROM clients c
        LEFT JOIN visits v
            ON c.id = v.client_id
           AND date(substr(v.check_in_time, 1, 10)) BETWEEN ? AND ?
        WHERE c.is_active = 1
        GROUP BY c.id, c.name, c.surname, c.email, c.price_per_day, c.billing_type, c.exclude_from_emails
        ORDER BY c.name, c.surname
        """,
        (month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    sent = 0
    skipped = 0

    for client in rows:
        visit_count = int(client["visit_count"] or 0)

        # Only email clients who actually came in this month
        if visit_count == 0:
            skipped += 1
            continue
        if int(client["exclude_from_emails"] or 0) == 1:
            skipped += 1
            continue
        if not (client["email"] or "").strip():
            skipped += 1
            continue

        billing_type = client["billing_type"] or "per_session"
        price_per_day = float(client["price_per_day"] or 0.0)
        if billing_type == "monthly":
            gym_total = price_per_day
        else:
            gym_total = visit_count * price_per_day
        supp_rows, supp_total = get_client_supplements_for_period(client["id"], month_start_str, month_end_str)
        grand_total = gym_total + supp_total

        try:
            send_monthly_statement_email(
                client,
                billing_month=billing_month,
                month_start_str=month_start_str,
                month_end_str=month_end_str,
                visit_count=visit_count,
                gym_total=gym_total,
                supplement_rows=supp_rows,
                supplement_total=supp_total,
                grand_total=grand_total,
                force=False,
            )
            sent += 1
        except Exception as e:
            print(f"[JOB] Email error for client {client['id']}: {e}")

    print(f"[JOB] Statements: sent={sent}, skipped={skipped}")

    # Owner summary report (includes all clients, not just emailed ones)
    report_data = []
    for client in rows:
        visit_count = int(client["visit_count"] or 0)
        price_per_day = float(client["price_per_day"] or 0.0)
        billing_type = client["billing_type"] or "per_session"
        supp_rows, supp_total = get_client_supplements_for_period(client["id"], month_start_str, month_end_str)
        if billing_type == "monthly":
            session_total = price_per_day if visit_count > 0 else 0.0
        else:
            session_total = visit_count * price_per_day
        grand_total = session_total + supp_total
        paid = month_is_paid(client["id"], billing_month)
        report_data.append(
            {
                "client_id": client["id"],
                "name": client["name"],
                "surname": client["surname"],
                "price_per_day": price_per_day,
                "visit_count": visit_count,
                "session_total": session_total,
                "supplements_total": supp_total,
                "grand_total": grand_total,
                "is_paid": paid,
            }
        )

    try:
        send_owner_monthly_report_via_email(month_label, report_data)
    except Exception as e:
        print(f"[JOB] Error sending owner report: {e}")


_scheduler = None


def start_scheduler():
    """
    Scheduler policy (anti-spam):
    - Daily check-in PDF: every day at 20:30.
    - Monthly statements: last day of month at 20:30. (toggle via STATEMENTS_SCHEDULER_ENABLED)
    - Payment email scanner: optional, every 30 minutes. (toggle via PAYMENT_SCANNER_ENABLED)
    """
    global _scheduler
    if _scheduler:
        return _scheduler

    _scheduler = BackgroundScheduler()

    _scheduler.add_job(
        backup_database,
        "cron",
        hour=2,
        minute=0,
        id="daily_backup",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    _scheduler.add_job(
        generate_daily_checkin_pdf,
        "cron",
        hour=20,
        minute=30,
        id="daily_checkin_pdf",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    if STATEMENTS_SCHEDULER_ENABLED:
        _scheduler.add_job(
            send_monthly_statements_job,
            "cron",
            day="last",
            hour=20,
            minute=30,
            id="monthly_statements",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    if PAYMENT_SCANNER_ENABLED:
        _scheduler.add_job(
            payment_scanner_job,
            "interval",
            minutes=30,
            id="payment_scanner",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    _scheduler.start()
    print("[SCHED] Scheduler started.")
    return _scheduler


def shutdown_everything(*_args):
    global _scheduler
    try:
        if _scheduler:
            _scheduler.shutdown(wait=False)
            _scheduler = None
            print("[SCHED] Scheduler stopped.")
    finally:
        raise SystemExit(0)


# ---------------- KIOSK + API ROUTES ----------------

@app.get("/kiosk")
def kiosk():
    """Public check-in screen. Show on front/public monitor — no admin functions."""
    return render_template("kiosk_checkin.html")


@app.get("/api/kiosk/status")
def api_kiosk_status():
    """Kiosk polling endpoint: returns scanner health + auto-scan state + last check-in status."""
    scanner_online = False
    scanner_message = "Scanner not reachable"

    try:
        base = ensure_scanner_url()
        if base and _scanner_probe(base):
            scanner_online = True
            scanner_message = f"OK ({base})"
    except Exception as e:
        scanner_message = str(e)

    kiosk_status = "Waiting for scan..."
    if AUTO_SCAN_ENABLED:
        kiosk_status = "Auto-scan active — place finger on sensor"
    elif not scanner_online:
        kiosk_status = "Scanner offline — use manual check-in"

    return jsonify({
        "scanner": {
            "online": scanner_online,
            "message": scanner_message,
        },
        "kiosk": {
            "auto_scan": AUTO_SCAN_ENABLED,
            "status": kiosk_status,
        },
    })


@app.get("/api/checkins/today")
def api_checkins_today():
    """Returns today's check-in list for the kiosk screen."""
    today_str = date.today().isoformat()
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT c.name, c.surname, v.check_in_time
        FROM visits v
        JOIN clients c ON c.id = v.client_id
        WHERE date(substr(v.check_in_time, 1, 10)) = ?
        ORDER BY v.check_in_time DESC
        LIMIT 100
        """,
        (today_str,),
    )
    rows = cur.fetchall()
    conn.close()

    items = []
    for r in rows:
        items.append({
            "name": f"{r['name']} {r['surname']}",
            "time": iso_to_time_str(r["check_in_time"])[:5],
        })

    return jsonify({"date": today_str, "items": items})


@app.get("/monthly_attendance")
def monthly_attendance():
    """Monthly attendance overview — visits per client for the selected month."""
    selected_month = _parse_billing_month(request.args.get("month"))
    month_start_str, month_end_str = _month_start_end_from_billing_month(selected_month)
    search = (request.args.get("q") or "").strip().lower()

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            c.surname,
            COUNT(DISTINCT v.id) AS visit_count
        FROM clients c
        LEFT JOIN visits v
            ON c.id = v.client_id
           AND date(substr(v.check_in_time, 1, 10)) BETWEEN ? AND ?
        WHERE c.is_active = 1
        GROUP BY c.id, c.name, c.surname
        ORDER BY visit_count DESC, c.name, c.surname
        """,
        (month_start_str, month_end_str),
    )
    rows = cur.fetchall()
    conn.close()

    attendance = []
    for r in rows:
        if search:
            full = f"{r['name']} {r['surname']}".lower()
            if search not in full:
                continue
        attendance.append({
            "id": r["id"],
            "name": r["name"],
            "surname": r["surname"],
            "visit_count": r["visit_count"] or 0,
        })

    return render_template(
        "monthly_attendance.html",
        attendance=attendance,
        month_label=selected_month,
        search=search,
    )


# ---------------- MAIN ----------------
if __name__ == "__main__":
    init_db()
    try:
        ensure_scanner_url(force_probe=True)
    except Exception as e:
        print(f"[SCANNER] Startup detection error: {e}")

    if SCHEDULER_ENABLED:
        start_scheduler()

    signal.signal(signal.SIGINT, shutdown_everything)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)