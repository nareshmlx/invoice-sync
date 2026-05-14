"""
invoice_sync.py
---------------
Downloads food delivery invoice PDFs from Gmail and uploads them to Google Drive.

Usage:
    uv run invoice_sync.py                  # current month
    uv run invoice_sync.py --month 2026-05  # specific month

Setup (one-time):
    1. Copy .env.example → .env and fill in your values.
    2. Place credentials.json (OAuth Desktop App) in the same directory.
"""

import argparse
import base64
import calendar
import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
import os

# ── Google API ────────────────────────────────────────────────────────────────
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaInMemoryUpload

load_dotenv()

# ── Config (from .env) ────────────────────────────────────────────────────────
CREDENTIALS_FILE    = os.getenv("CREDENTIALS_FILE", "credentials.json")
TOKEN_FILE          = os.getenv("TOKEN_FILE", "token.json")
DRIVE_PARENT_FOLDER = os.getenv("DRIVE_PARENT_FOLDER", "FoodReceipts")
TIMEZONE            = os.getenv("TIMEZONE", "UTC")

# Validate required config
try:
    ZoneInfo(TIMEZONE)
except Exception:
    sys.exit(f"[ERROR] Invalid TIMEZONE='{TIMEZONE}' in .env — use a valid tz name, e.g. Asia/Kolkata")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive",
]

# Invoice sources — extend this list to add more senders.
# Built after load_dotenv() so env vars are available.
INVOICE_RULES = [
    {
        "sender_query": f"from:{os.getenv('ZOMATO_SENDER', 'noreply@zomato.com')}",
        "keep_prefix": ["order_id_"],
        "label": "Zomato",
    },
    {
        "sender_query": f"from:{os.getenv('EATCLUB_SENDER', 'noreply@eatclub.in')}",
        "keep_prefix": ["invoice", "order"],
        "label": "EatClub",
    },
]


# ── Auth ──────────────────────────────────────────────────────────────────────
def get_credentials() -> Credentials:
    creds = None
    if Path(TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not Path(CREDENTIALS_FILE).exists():
                sys.exit(
                    f"[ERROR] {CREDENTIALS_FILE} not found.\n"
                    "Download it from Google Cloud Console → APIs & Services → Credentials\n"
                    "(OAuth 2.0 Client ID → Desktop app)"
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
        print(f"[AUTH] Token saved to {TOKEN_FILE}")

    return creds


# ── Gmail helpers ─────────────────────────────────────────────────────────────
def build_date_query(year: int, month: int) -> str:
    last_day = calendar.monthrange(year, month)[1]
    return f"after:{year}/{month:02d}/01 before:{year}/{month:02d}/{last_day}"


def get_attachment_bytes(gmail, user_id: str, msg_id: str, attachment_id: str) -> bytes:
    att = gmail.users().messages().attachments().get(
        userId=user_id, messageId=msg_id, id=attachment_id
    ).execute()
    return base64.urlsafe_b64decode(att["data"])


def fetch_invoices(gmail, rule: dict, date_query: str, user_id: str = "me") -> list[dict]:
    query = f"{rule['sender_query']} has:attachment {date_query}"
    print(f"\n[GMAIL] Searching: {query}")

    tz = ZoneInfo(TIMEZONE)
    results = []
    page_token = None

    while True:
        resp = gmail.users().messages().list(
            userId=user_id, q=query, pageToken=page_token
        ).execute()

        messages = resp.get("messages", [])
        if not messages:
            break

        for m in messages:
            msg = gmail.users().messages().get(
                userId=user_id, id=m["id"], format="full"
            ).execute()

            date_ms  = int(msg["internalDate"]) // 1000
            msg_date = datetime.datetime.fromtimestamp(date_ms, tz=tz).strftime("%Y-%m-%d")

            for part in msg.get("payload", {}).get("parts", []):
                filename  = part.get("filename", "")
                mime_type = part.get("mimeType", "")
                att_id    = part.get("body", {}).get("attachmentId")

                if not filename or not att_id:
                    continue
                if mime_type != "application/pdf":
                    continue

                fname_lower = filename.lower()
                prefixes    = rule["keep_prefix"]
                if prefixes and not any(fname_lower.startswith(p) for p in prefixes):
                    print(f"  [SKIP] {filename}")
                    continue

                print(f"  [FOUND] {filename}  ({msg_date})")
                data = get_attachment_bytes(gmail, user_id, m["id"], att_id)
                results.append({"filename": filename, "data": data, "date": msg_date})

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    return results


# ── Drive helpers ─────────────────────────────────────────────────────────────
def find_folder(drive, name: str, parent_id: str | None = None) -> str | None:
    safe = name.replace("'", "\\'")
    q = f"mimeType='application/vnd.google-apps.folder' and name='{safe}' and trashed=false"
    if parent_id:
        q += f" and '{parent_id}' in parents"
    resp = drive.files().list(q=q, fields="files(id, name)", spaces="drive").execute()
    files = resp.get("files", [])
    return files[0]["id"] if files else None


def get_or_create_folder(drive, name: str, parent_id: str | None = None) -> str:
    fid = find_folder(drive, name, parent_id)
    if fid:
        return fid
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        meta["parents"] = [parent_id]
    f = drive.files().create(body=meta, fields="id").execute()
    print(f"  [CREATED FOLDER] {name}  (id={f['id']})")
    return f["id"]


def list_drive_files(drive, folder_id: str) -> dict[str, str]:
    existing = {}
    page_token = None
    while True:
        resp = drive.files().list(
            q=f"'{folder_id}' in parents and mimeType='application/pdf' and trashed=false",
            fields="nextPageToken, files(id, name)",
            pageToken=page_token,
        ).execute()
        for f in resp.get("files", []):
            existing[f["name"]] = f["id"]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return existing


def upload_or_update(drive, folder_id: str, filename: str, data: bytes, existing: dict):
    media = MediaInMemoryUpload(data, mimetype="application/pdf", resumable=False)
    if filename in existing:
        file_id = existing[filename]
        drive.files().update(fileId=file_id, media_body=media).execute()
        print(f"  [UPDATED] {filename}  (id={file_id})")
    else:
        meta = {"name": filename, "parents": [folder_id]}
        f = drive.files().create(body=meta, media_body=media, fields="id").execute()
        print(f"  [UPLOADED] {filename}  (id={f['id']})")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Sync food order invoices → Google Drive")
    parser.add_argument("--month", type=str, default=None,
                        help="Month in YYYY-MM format (default: current month)")
    args = parser.parse_args()

    if args.month:
        try:
            dt = datetime.datetime.strptime(args.month, "%Y-%m")
        except ValueError:
            sys.exit("[ERROR] --month must be YYYY-MM format, e.g. 2026-05")
    else:
        dt = datetime.datetime.now()

    year, month   = dt.year, dt.month
    month_label   = dt.strftime("%B %Y")
    month_folder  = dt.strftime("%b%y").lower()   # e.g. "may26"
    date_query    = build_date_query(year, month)

    print(f"\n{'='*55}")
    print(f"  Invoice Sync — {month_label}")
    print(f"  Target        : {DRIVE_PARENT_FOLDER}/{month_folder}")
    print(f"{'='*55}")

    creds = get_credentials()
    gmail = build("gmail", "v1", credentials=creds)
    drive = build("drive", "v3", credentials=creds)

    # Resolve Drive folder: FoodReceipts > may26 (create if missing)
    print(f"\n[DRIVE] Resolving folder {DRIVE_PARENT_FOLDER}/{month_folder}...")
    parent_id = get_or_create_folder(drive, DRIVE_PARENT_FOLDER)
    folder_id = get_or_create_folder(drive, month_folder, parent_id)
    print(f"  Folder ID: {folder_id}")

    # Fetch all invoices
    all_invoices = []
    for rule in INVOICE_RULES:
        invoices = fetch_invoices(gmail, rule, date_query)
        for inv in invoices:
            inv["source"] = rule["label"]
        all_invoices.extend(invoices)

    if not all_invoices:
        print(f"\n[INFO] No invoices found for {month_label}.")
        return

    # Skip weekends
    weekday_invoices = []
    for inv in all_invoices:
        d = datetime.datetime.strptime(inv["date"], "%Y-%m-%d")
        if d.weekday() >= 5:
            print(f"  [WEEKEND SKIP] {inv['filename']}  ({inv['date']})")
        else:
            weekday_invoices.append(inv)

    if not weekday_invoices:
        print(f"\n[INFO] All invoices fall on weekends — nothing to upload.")
        return

    # Rename to DD-MM.pdf; add source suffix on same-day collision
    date_counts: dict[str, int] = {}
    for inv in weekday_invoices:
        date_counts[inv["date"]] = date_counts.get(inv["date"], 0) + 1

    for inv in weekday_invoices:
        d = datetime.datetime.strptime(inv["date"], "%Y-%m-%d")
        base = f"{d.day:02d}-{d.month:02d}"
        inv["upload_name"] = f"{base}_{inv['source'].lower()}.pdf" \
            if date_counts[inv["date"]] > 1 else f"{base}.pdf"

    print(f"\n[DRIVE] Checking existing files in folder...")
    existing_files = list_drive_files(drive, folder_id)
    print(f"  {len(existing_files)} existing PDFs found in folder")

    print(f"\n[DRIVE] Uploading {len(weekday_invoices)} invoice(s)...")
    for inv in weekday_invoices:
        upload_or_update(drive, folder_id, inv["upload_name"], inv["data"], existing_files)

    print(f"\n✅ Done! {len(weekday_invoices)} invoice(s) synced for {month_label}.")
    print(f"   Drive folder: https://drive.google.com/drive/folders/{folder_id}")


if __name__ == "__main__":
    main()
