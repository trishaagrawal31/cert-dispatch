# Certificate Automation Control Center

A free local Python tool that stages certificates, reads student records and settings from Google Sheets, and sends approved certificates through Gmail. It uses no AI or paid APIs.

## Safety: approval is required before email

- `--stage` only matches or generates certificates; it never sends email.
- With `HUMAN_IN_THE_LOOP=TRUE` (the default), a student row must have `Status` exactly `Approved` before `--send` considers it.
- With `HUMAN_IN_THE_LOOP=FALSE`, only staged rows marked `Ready to Send` or `Approved` can be sent.
- Every send run prints the recipient list and requires typing `SEND` at a final CLI prompt. Any other input sends nothing.
- A successful send changes the row to `Sent`. A failure changes it to `Error` and records the error detail.

Review the staged certificate and recipient before approving. Do not share the control-center Sheet with people who should not be able to approve messages.

## Requirements

- Python 3.10+
- A Google account and a free Google Cloud project
- Gmail with 2-Step Verification and App Password access
- Tesseract OCR and Poppler for scanned PDFs and image certificates
- For local `.pptx`/`.docx` template output as PDF, install free **LibreOffice** and make `soffice` available on `PATH`. For DOCX, `docx2pdf` is also supported where Microsoft Word is already installed. No paid API is used.

## 1. Install

From the project directory in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set `SERVICE_ACCOUNT_JSON` to the path of your downloaded key. `GOOGLE_SHEET_ID` should be left blank for the first run. Fill in `GMAIL_SENDER`; the same address is used to share the new Sheet. Keep `.env` and the service-account JSON private; never commit them.

## 2. Create the free Google Cloud service account

1. In [Google Cloud Console](https://console.cloud.google.com/), create or select a project.
2. Under **APIs & Services → Library**, enable **Google Sheets API**, **Google Drive API**, and **Google Slides API**.
3. Go to **IAM & Admin → Service Accounts** and create a service account.
4. Open it, select **Keys → Add key → Create new key → JSON**, and download the key.
5. Store that JSON securely on your computer and set its path as `SERVICE_ACCOUNT_JSON` in `.env`.

The script uses service-account authentication. No billing account or paid API is needed. When folders or templates are used, share them with the service account's email address and grant the access described below.

## 3. Create the control-center Sheet

Set `GMAIL_SENDER`, then run:

```powershell
python main.py --init
```

This creates **Certificate Automation Control Center**, adds three tabs, shares the Sheet with `GMAIL_SENDER` as an editor without sending a notification, saves the new ID into `.env`, and prints the Sheet URL.

The `Students` tab has these columns:

```text
Student Name | Email | Course | Status | Matched File | Match Score | Timestamp | Notes
```

Add a row per student. To stage a student, leave `Status` blank or set it to `Pending`. The `Settings` tab controls the workflow:

| Setting | Default | Options |
|---|---|---|
| `WORKFLOW_MODE` | `MATCH_EXISTING` | `MATCH_EXISTING`, `GENERATE_TEMPLATE` |
| `SOURCE_LOCATION` | `DRIVE` | `DRIVE`, `LOCAL` |
| `HUMAN_IN_THE_LOOP` | `TRUE` | `TRUE`, `FALSE` |
| `EMAIL_SUBJECT` | `Congratulations {{Student Name}}! Your Certificate is Ready` | Editable text |
| `EMAIL_BODY` | Greeting and course completion message | Editable text |

Email subject and body support `{{Student Name}}` and `{{Course}}`.

## 4. Configure certificate sources

### Match unlabeled existing certificates

Set `WORKFLOW_MODE` to `MATCH_EXISTING`.

- **Drive:** Keep `SOURCE_LOCATION` as `DRIVE`, set `DRIVE_EXISTING_CERTS_FOLDER_ID` to the folder ID from its URL, and share the folder with the service account as a viewer.
- **Local:** Set `SOURCE_LOCATION` to `LOCAL` and `LOCAL_EXISTING_CERTS_FOLDER` to a folder path. Local scanning includes nested folders.

The source folder may contain PDF, BMP, JPEG, PNG, TIFF, or WebP files. Drive collection is non-recursive and downloads into a temporary directory, which is cleaned after staging. Matched Drive files are fetched again at send time. Match threshold is 90; ambiguous ties are left unmatched. Unmatched file names, extracted-text previews, and timestamps are recorded in `Unmatched_Files`.

Digital PDF text is extracted with `pypdf`. If it contains fewer than 10 characters, the tool uses OCR. Scanned PDFs require both **Tesseract OCR** and **Poppler** installed locally and available on `PATH`. Images use Tesseract directly.

### Generate from a template

Set `WORKFLOW_MODE` to `GENERATE_TEMPLATE`.

- **Drive:** Set `SOURCE_LOCATION` to `DRIVE`, set `DRIVE_TEMPLATE_SLIDES_ID` to the Google Slides template ID, and share the template with the service account with permission to copy/edit it.
- **Local:** Set `SOURCE_LOCATION` to `LOCAL` and `LOCAL_TEMPLATE_PATH` to a `.pptx` or `.docx` template.

Use the literal placeholders `{{Student Name}}` and `{{Course}}` in the template. The tool creates a per-student PDF. Google Slides is customized via the free Slides API and exported to PDF. Local Office files are edited with `python-pptx`/`python-docx` and converted using LibreOffice; DOCX can alternatively use `docx2pdf` if Microsoft Word is installed.

Generated PDFs are kept in `.certificate_staging` locally. If `DRIVE_ARCHIVE_FOLDER_ID` is set, the control-center Sheet is moved to that Drive folder and generated PDFs are uploaded there; `Notes` stores the Drive file reference used by `--send`. The service account needs editor access to the archive folder.

## 5. Gmail App Password

1. Enable 2-Step Verification for the Gmail account.
2. In Google Account **Security**, create an **App Password** (availability may depend on account type or organization policy).
3. Put your Gmail address in `GMAIL_SENDER` and the 16-character App Password in `GMAIL_APP_PASSWORD`.

Do not use your regular Gmail password. Store and share the App Password as a secret and revoke it when no longer needed.

## 6. Stage, approve, send

Stage certificates:

```powershell
python main.py --stage
```

Staging never sends email. It changes matched/generated rows to `Pending Approval` when the human-in-the-loop setting is `TRUE`; change a row's status to exactly `Approved` after reviewing it. If the setting is `FALSE`, stage writes `Ready to Send`.

Send eligible staged certificates:

```powershell
python main.py --send
```

The script lists the recipients and asks for the exact word `SEND`. It sends nothing unless this confirmation is entered and the status rule above is satisfied. Certificates are attached as PDFs with a clean `{Student Name}_Certificate.pdf` filename. A successful send records `Sent` and a UTC timestamp. Failed sends are recorded as `Error` with the staged-file reference preserved in `Notes`; after fixing the issue, explicitly set the status back to `Approved` (HITL on) or `Ready to Send` (HITL off) before retrying with `--send`.

## Troubleshooting

- **Permission denied:** Share the Sheet/source/template/archive folder with the service-account email. The Gmail sender address is not the service account.
- **OCR/Poppler error:** Install Tesseract and Poppler and confirm their executables are on `PATH`.
- **Local Office conversion error:** Install LibreOffice and ensure `soffice` is available. `docx2pdf` needs Microsoft Word on supported systems.
- **Gmail authentication error:** Verify 2-Step Verification, App Password, sender address, and outbound SMTP SSL access on port 465.
- **No students staged/sent:** Confirm student `Status` is blank or `Pending` before staging. For sending, verify each row's status follows the current `HUMAN_IN_THE_LOOP` setting and that `Notes` contains staged certificate metadata.
