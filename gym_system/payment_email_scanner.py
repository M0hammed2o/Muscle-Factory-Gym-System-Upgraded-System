# payment_email_scanner.py
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, date
from typing import Callable, List, Tuple, Optional

from PIL import Image
import pytesseract

from gmail_reader import (
    get_gmail_service,
    search_messages,
    get_message,
    download_attachments_from_message,
    mark_message_processed,
)

# --- OCR helpers (kept local to this module) ---
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def _normalize(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _preprocess(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    w, h = img.size
    img = img.resize((w * 2, h * 2), Image.LANCZOS)
    gray = img.convert("L")
    threshold = 165
    bw = gray.point(lambda p: 255 if p > threshold else 0)
    return bw


def _ocr_image(path: str) -> str:
    with Image.open(path) as img:
        img = _preprocess(img)
        config = r"--oem 3 --psm 6"
        t = pytesseract.image_to_string(img, config=config) or ""
        t = t.replace("\r", "\n")
        t = re.sub(r"[ \t]+", " ", t)
        return t.strip()


def _extract_amount(text: str) -> Optional[float]:
    if not text:
        return None

    t = text.replace("\n", " ")

    # matches amounts like: R 1,234.56 or 1234.56 or 1 234,56
    pattern = re.compile(r"(?:\bR\b\s*)?(\d[\d\s,]*[.,]\d{2})")

    candidates = []
    for m in pattern.finditer(t):
        raw = m.group(1).replace(" ", "")
        # If it looks like 1 234,56 (comma decimal), convert
        if raw.count(",") >= 1 and raw.count(".") == 0:
            raw = raw.replace(",", ".")
        else:
            raw = raw.replace(",", "")

        try:
            val = float(raw)
            if 1.0 <= val <= 50000.0:
                candidates.append(val)
        except ValueError:
            pass

    return max(candidates) if candidates else None


def _contains_name_surname(text: str, name: str, surname: str) -> bool:
    t = _normalize(text)
    n = _normalize(name)
    sn = _normalize(surname)
    if not n or not sn:
        return False
    if f"{n} {sn}" in t:
        return True
    if f"{sn} {n}" in t:
        return True
    # fallback: both present somewhere
    return (n in t) and (sn in t)


def _current_billing_month() -> str:
    today = date.today()
    return f"{today.year:04d}-{today.month:02d}"


def scan_payment_emails_and_mark_paid(
    upload_dir: str,
    load_active_clients_for_matching_fn: Callable[[], List[object]],
    month_is_paid_fn: Callable[[int, str], bool],
    mark_client_paid_fn: Callable[[int, str, float, str], None],
    days_back: int = 14,
    max_messages: int = 20,
    processed_label: str = "NG_PROCESSED",
) -> Tuple[int, int]:
    """
    Returns: (emails_processed, payments_matched)

    Requirements:
    - Gmail OAuth set up (credentials.json + token.json created after login)
    - Tesseract installed and configured in your main app (or system PATH)
    """
    os.makedirs(upload_dir, exist_ok=True)

    service = get_gmail_service()

    # Search: exclude processed label
    after_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y/%m/%d")

    query = f'has:attachment newer_than:{days_back}d -label:{processed_label}'
    # You can tighten query later, e.g. subject keywords:
    # query = f'(subject:payment OR subject:EFT OR subject:proof) has:attachment newer_than:{days_back}d -label:{processed_label}'

    msg_ids = search_messages(service, query=query, max_results=max_messages)

    clients = load_active_clients_for_matching_fn()
    # Expect rows with keys: id, name, surname (sqlite row or dict-like)
    # We normalize into dicts
    client_list = []
    for c in clients:
        try:
            client_list.append({"id": int(c["id"]), "name": c["name"], "surname": c["surname"]})
        except Exception:
            # fallback for tuple-like rows
            client_list.append({"id": int(c[0]), "name": c[1], "surname": c[2]})

    billing_month = _current_billing_month()

    processed = 0
    matched = 0

    for msg_id in msg_ids:
        try:
            msg = get_message(service, msg_id)
            attachments = download_attachments_from_message(service, msg, upload_dir)
            processed += 1

            best_match = None
            best_amount = None

            # OCR only image attachments (skip PDFs in this basic version)
            for fp in attachments:
                ext = os.path.splitext(fp.lower())[1]
                if ext not in IMG_EXT:
                    continue

                text = _ocr_image(fp)
                if not text:
                    continue

                amt = _extract_amount(text)

                # Try to match a client
                for c in client_list:
                    if _contains_name_surname(text, c["name"], c["surname"]):
                        best_match = c
                        best_amount = amt
                        break

                if best_match:
                    break

            if best_match:
                cid = best_match["id"]
                if not month_is_paid_fn(cid, billing_month):
                    mark_client_paid_fn(cid, billing_month, float(best_amount or 0.0), method="Email OCR")
                    matched += 1

            # Mark processed regardless to avoid looping same emails forever
            mark_message_processed(service, msg_id, label_name=processed_label)

        except Exception:
            # If any message fails, do NOT crash the whole scan
            try:
                mark_message_processed(service, msg_id, label_name=processed_label)
            except Exception:
                pass

    return processed, matched