# Invoice Sync

Downloads food delivery invoice PDFs (Zomato, EatClub) from Gmail and uploads them to a Google Drive folder, organized by month. Skips weekend receipts. Renames files to `DD-MM.pdf` format.

## Folder structure in Drive

```
FoodReceipts/
├── apr26/
│   ├── 02-04.pdf
│   └── 03-04.pdf
└── may26/
    ├── 01-05.pdf
    └── 02-05.pdf
```

## One-time setup

### 1. Google Cloud credentials

1. Go to [console.cloud.google.com](https://console.cloud.google.com) — sign in as your **personal** Gmail account
2. Create a project → enable **Gmail API** and **Google Drive API**
3. **OAuth consent screen** → External → add your Gmail as a test user
4. **Credentials** → Create → OAuth client ID → Desktop app → Download JSON
5. Rename the file to `credentials.json` and place it in this directory

### 2. Environment config

```bash
cp .env.example .env
```

Edit `.env` — defaults work for most fields. At minimum set your timezone:

```env
TIMEZONE=Asia/Kolkata
DRIVE_PARENT_FOLDER=FoodReceipts
ZOMATO_SENDER=noreply@zomato.com
EATCLUB_SENDER=noreply@eatclub.in
```

## Usage

```bash
# Current month
uv run invoice_sync.py

# Specific month
uv run invoice_sync.py --month 2026-05
```

First run opens a browser for Google OAuth. After that, `token.json` handles auth silently.

## What gets synced

| Source  | Kept files                   | Skipped                                |
|---------|------------------------------|----------------------------------------|
| Zomato  | `Order_ID_*.pdf`             | `Order_Invoice_*.pdf`, `User_Charge_*` |
| EatClub | `invoice*.pdf`, `order*.pdf` | everything else                        |

Weekend invoices (Sat/Sun) are always skipped.

Same-day Zomato + EatClub → `DD-MM_zomato.pdf` / `DD-MM_eatclub.pdf` to avoid collision.

## Files

| File                | Purpose                                    |
|---------------------|--------------------------------------------|
| `invoice_sync.py`   | Main script                                |
| `.env`              | Your config (not committed)                |
| `.env.example`      | Config template                            |
| `credentials.json`  | Google OAuth credentials (not committed)   |
| `token.json`        | Auto-generated OAuth token (not committed) |
