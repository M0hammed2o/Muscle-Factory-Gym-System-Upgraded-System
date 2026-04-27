# gmail_reader.py
from __future__ import annotations

import base64
import os
from typing import List, Optional, Tuple

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

# If modifying these scopes, delete token.json.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

DEFAULT_PROCESSED_LABEL = "NG_PROCESSED"


def get_gmail_service(credentials_path: str = "credentials.json", token_path: str = "token.json"):
    """
    OAuth login:
    - Requires credentials.json (Google Cloud OAuth client)
    - Creates token.json after first login
    """
    creds = None

    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(token_path, "w", encoding="utf-8") as f:
            f.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def _get_or_create_label_id(service, label_name: str) -> str:
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    for l in labels:
        if l.get("name") == label_name:
            return l.get("id")

    # Create label
    body = {
        "name": label_name,
        "labelListVisibility": "labelShow",
        "messageListVisibility": "show",
    }
    created = service.users().labels().create(userId="me", body=body).execute()
    return created["id"]


def search_messages(
    service,
    query: str,
    max_results: int = 10,
) -> List[str]:
    """
    Returns list of message IDs.
    """
    results = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    messages = results.get("messages", [])
    return [m["id"] for m in messages]


def get_message(service, msg_id: str):
    return service.users().messages().get(userId="me", id=msg_id, format="full").execute()


def _walk_parts(payload) -> List[dict]:
    parts = []
    stack = [payload]
    while stack:
        p = stack.pop()
        if not p:
            continue
        if "parts" in p and p["parts"]:
            stack.extend(p["parts"])
        else:
            parts.append(p)
    return parts


def download_attachments_from_message(
    service,
    message: dict,
    output_dir: str,
    allowed_ext: Optional[Tuple[str, ...]] = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".pdf"),
) -> List[str]:
    """
    Downloads attachments to output_dir and returns list of file paths.
    """
    os.makedirs(output_dir, exist_ok=True)

    msg_id = message["id"]
    payload = message.get("payload", {})
    parts = _walk_parts(payload)

    saved = []
    for part in parts:
        filename = part.get("filename") or ""
        body = part.get("body", {}) or {}
        att_id = body.get("attachmentId")

        if not filename or not att_id:
            continue

        ext = os.path.splitext(filename.lower())[1]
        if allowed_ext and ext not in allowed_ext:
            continue

        att = service.users().messages().attachments().get(userId="me", messageId=msg_id, id=att_id).execute()
        data = att.get("data")
        if not data:
            continue

        file_bytes = base64.urlsafe_b64decode(data.encode("UTF-8"))
        safe_name = filename.replace("/", "_").replace("\\", "_")
        out_path = os.path.join(output_dir, f"{msg_id}_{safe_name}")
        with open(out_path, "wb") as f:
            f.write(file_bytes)

        saved.append(out_path)

    return saved


def mark_message_processed(
    service,
    msg_id: str,
    label_name: str = DEFAULT_PROCESSED_LABEL,
):
    """
    Adds a custom label (default: NG_PROCESSED) and optionally removes INBOX if you want.
    """
    label_id = _get_or_create_label_id(service, label_name)

    body = {
        "addLabelIds": [label_id],
        "removeLabelIds": [],  # optionally remove "INBOX"
    }
    service.users().messages().modify(userId="me", id=msg_id, body=body).execute()