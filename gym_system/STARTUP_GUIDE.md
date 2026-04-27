# Muscle Factory Gym System — Setup & Startup Guide

## What this system does

- Check-in screen for members (manual + fingerprint)
- Public kiosk screen for the front desk monitor
- Client management with per-session and monthly billing
- Monthly report and statements emailed to clients
- Supplement stock management
- Daily check-in PDF generated automatically at 20:30
- Monthly statements sent automatically on the last day of each month at 20:30

---

## One-time setup on a new or rebuilt laptop

### Step 1 — Install Python 3.11

Download from https://www.python.org/downloads/release/python-31111/  
During install: tick **"Add Python to PATH"** before clicking Install Now.

Verify it works:
```
python --version
```
Should print `Python 3.11.x`.

---

### Step 2 — Install Tesseract OCR

Download the installer from:  
https://github.com/UB-Mannheim/tesseract/wiki

Run the installer. **Use the default install path:**
```
C:\Program Files\Tesseract-OCR\tesseract.exe
```

If you change the path, update `config_local.py` line:
```python
TESSERACT_CMD = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
```

---

### Step 3 — Create the virtual environment

Open **Command Prompt** (cmd), navigate to the gym_system folder:
```
cd "C:\Users\junsm\Downloads\2026 Gym System Upgrade\gym_system"
```

Create a fresh virtual environment:
```
python -m venv .venv
```

Activate it:
```
.venv\Scripts\activate
```

Your prompt will now show `(.venv)` at the start.

---

### Step 4 — Install Python packages

With the virtual environment active:
```
pip install -r requirements.txt
```

This installs Flask, APScheduler, OCR, Gmail API, ReportLab, and all other required packages.

---

### Step 5 — Copy the gym database

Copy the latest `gym.db` from the old laptop into:
```
C:\...\gym_system\gym.db
```

The app will automatically detect and add any missing columns on first startup. No data will be lost.

Also copy these files if they exist on the old laptop:
- `credentials.json` (Gmail OAuth — needed for email scanning)
- `token.json` (Gmail login token — avoids re-authenticating)
- `uploads\` folder (EFT proof images)
- `static\logo.png` (gym logo)
- `check in list\` folder (historical PDFs)

---

### Step 6 — Start the fingerprint scanner service

The fingerprint service is a separate .NET application located at:
```
..\SecuGenScannerServiceNew\SecuGenScannerServiceNew\bin\Release\net8.0\SecuGenScannerServiceNew.exe
```

Start it by double-clicking `SecuGenScannerServiceNew.exe`, or it will be started automatically by `start_gym.bat` (see below).

The Flask app will detect it automatically. If the scanner service is offline, the system still works — staff can use manual check-in.

---

### Step 7 — Start the gym system manually (first time)

Open Command Prompt in the `gym_system` folder and run:
```
.venv\Scripts\activate
python app.py
```

Then open a browser and go to: **http://localhost:5000**

---

### Step 8 — Set up automatic startup (Windows Startup folder)

To make the system start automatically when the laptop boots:

1. Press **Win + R**, type `shell:startup`, press Enter
2. A folder opens — paste a **shortcut** to `start_gym.bat` here

To create the shortcut:
- Right-click `start_gym.bat` → "Create shortcut"
- Move the shortcut into the Startup folder

From now on, the gym system + scanner service will start automatically when the laptop turns on.

---

## Daily use

### Staff URL (front desk)
```
http://localhost:5000
```

### Public kiosk screen (second monitor / TV)
```
http://localhost:5000/kiosk
```
Open this in a browser on the public-facing monitor. It shows who has checked in today and whether auto-scan is active. No admin buttons are visible.

---

## Configuration file

All private settings are in `config_local.py`:

| Setting | What it does |
|---|---|
| `FLASK_SECRET_KEY` | Random secret — change this to any long random string |
| `DATABASE` | DB filename (`gym.db`) |
| `SMTP_USER` / `SMTP_PASS` | Gmail address and App Password for sending emails |
| `OWNER_EMAIL` / `OWNER_WIFE_EMAIL` | Who receives the monthly report |
| `BANK_ACCOUNT_NAME` / `BANK_ACCOUNT_NUMBER` | Shown in client statements |
| `SCHEDULER_ENABLED` | Set `True` to enable automatic PDF and email jobs |
| `STATEMENTS_SCHEDULER_ENABLED` | Set `True` to auto-send statements on last day of month |
| `PAYMENT_SCANNER_ENABLED` | Set `True` to auto-scan Gmail every 30 min for EFT proofs (requires OCR + Gmail OAuth) |
| `TESSERACT_CMD` | Path to tesseract.exe |

---

## Scheduler jobs (automatic)

| Job | Schedule | What it does |
|---|---|---|
| Daily check-in PDF | Every day at 20:30 | Generates PDF for the day in `check in list/` |
| Monthly statements | Last day of month at 20:30 | Emails clients who visited that month |
| Payment email scanner | Every 30 min (only if enabled) | Scans Gmail for EFT proof attachments |

---

## Upgrading from the old system (safe migration)

When you copy the old `gym.db` to the new folder:

1. The app detects missing columns automatically on startup
2. It adds `billing_type` (per session vs monthly) if missing — defaults to `per_session`
3. It adds `exclude_from_emails` if missing — defaults to include all clients
4. All other tables are created if missing (email_log, fingerprint_templates, etc.)
5. No existing data is ever deleted or modified

---

## Troubleshooting

**Flask won't start**  
→ Make sure `.venv` is activated: run `.venv\Scripts\activate` first

**"No module named flask"**  
→ Run `pip install -r requirements.txt` with the venv active

**Scanner not detected**  
→ Start `SecuGenScannerServiceNew.exe` first. Check it's running in Task Manager.  
→ The system works without it (manual check-in still works)

**OCR not working / EFT upload fails**  
→ Install Tesseract at `C:\Program Files\Tesseract-OCR\tesseract.exe`  
→ Restart Flask after installing

**Emails not sending**  
→ Check `SMTP_USER` and `SMTP_PASS` in `config_local.py`  
→ The SMTP_PASS must be a Gmail App Password, not your normal Gmail password  
→ Generate one at: myaccount.google.com → Security → 2-Step Verification → App passwords

**Gmail email scanning not working**  
→ `credentials.json` must be present in the `gym_system` folder  
→ On first run of "Scan payment emails", a browser window will open to authorise — do this once  
→ `token.json` is saved automatically and used for future runs

**Database locked / app crashes on startup**  
→ Another Python/Flask process may already be running. Open Task Manager, end any `python.exe` processes, then restart.
