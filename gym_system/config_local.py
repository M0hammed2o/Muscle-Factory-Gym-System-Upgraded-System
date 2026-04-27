# config_local.py (LOCAL PC ONLY - do not commit to github)

FLASK_SECRET_KEY = "replace_with_long_random_secret"

# DB name (stored in same folder as app.py)
DATABASE = "gym.db"

GYM_NAME = "Muscle Factory"

# Bank details
BANK_ACCOUNT_NAME = "Mr. M.S. Rahman"
BANK_NAME = "Standard Bank"
BANK_ACCOUNT_NUMBER = "250 503 816"
BANK_BRANCH_CODE = "043826"
PAYMENT_REFERENCE_INSTRUCTION = "Please use your Name + Surname as reference. Email Proof Of Payment to the MuscleFactorybilling@gmail.com."

# Gmail SMTP (use a Gmail App Password, not your normal password)
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = "musclefactorybilling@gmail.com"
SMTP_PASS = "rsfqehsyfhugivrg"

OWNER_EMAIL = "saleemrahman24@gmail.com" #saleemrahman24@gmail.com
OWNER_WIFE_EMAIL = "fazila0424@gmail.com" #fazila0424@gmail.com

# Gmail API label used to mark processed payment emails
GMAIL_PROCESSED_LABEL = "NG_PROCESSED"

# Scanner
SCANNER_BASE_URL = "https://localhost:7076"
SCANNER_VERIFY_SSL = False

SCANNER_CANDIDATES = [
    "http://localhost:5196",
    "http://127.0.0.1:5196",
    "https://localhost:7076",
    "http://localhost:7076",
    "http://localhost:5001",
    "http://127.0.0.1:5001",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]

# Feature flags
SCHEDULER_ENABLED = True           # Enables APScheduler (daily PDFs + monthly emails)
STATEMENTS_SCHEDULER_ENABLED = True  # Monthly statements job on last day of month @ 20:30
PDF_SCHEDULER_ENABLED = True       # Daily check-in PDF at 20:30
PAYMENT_SCANNER_ENABLED = False    # Set True to auto-scan Gmail every 30min for EFT proofs

# Scanner timeouts
SCANNER_ENROLL_TIMEOUT = 60
SCANNER_VERIFY_TIMEOUT = 8
LIVE_WAIT_MS = 8000
LIVE_POLL_MS = 800

# OCR
TESSERACT_CMD = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

# Auto-scan cooldown
AUTO_SCAN_COOLDOWN_SECONDS = 30

# Payment email scanning
# Only scan last X days if you want:
PAYMENT_SCAN_DAYS = 14