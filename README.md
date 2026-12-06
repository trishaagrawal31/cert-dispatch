# Certificate Automation Control Center

A free local Python tool that stages certificates, reads student records and settings from Google Sheets, and sends approved certificates through Gmail. It uses no AI or paid APIs.

## Safety: approval is required before email

- `--stage` only matches or generates certificates; it never sends email.
- `--draft` only creates or refreshes Gmail drafts for staged rows with `Status` exactly `Approved`; it never sends them.
- `--send` temporarily sets the configured Gmail alias's display name while sending each certificate, then restores its previous name.
- Other mail sent from the same account at that exact time may briefly use the temporary certificate sender name.
- With `HUMAN_IN_THE_LOOP=TRUE` (the default), a student row must have `Status` exactly `Approved` before `--send` considers it.
- With `HUMAN_IN_THE_LOOP=FALSE`, only staged rows marked `Ready to Send` or `Approved` can be sent.
- Every send run prints the recipient list and requires typing `SEND` at a final CLI prompt. Any other input sends nothing.
- A successful send changes the row to `Sent`. A failure changes it to `Error` and records the error detail.

Review the staged certificate and recipient before approving. Do not share the control-center Sheet with people who should not be able to approve messages.

## Requirements

- Python 3.10+
- A Google account and a free Google Cloud project
- A Gmail or Google Workspace account permitted to authorize this local app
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

Edit `.env` and set `SERVICE_ACCOUNT_JSON` to the path of your downloaded key. Create a blank Google Sheet in your own Drive, share it with the service account as an editor, and put its ID in `GOOGLE_SHEET_ID` before running `--init`. Fill in `GMAIL_SENDER` and customize `GMAIL_SENDER_NAME` for the email's visible sender. Keep `.env` and the service-account JSON private; never commit them.

## 2. Create the free Google Cloud service account

1. In [Google Cloud Console](https://console.cloud.google.com/), create or select a project.
2. Under **APIs & Services → Library**, enable **Google Sheets API**, **Google Drive API**, **Google Slides API**, and **Gmail API**.
3. Go to **IAM & Admin → Service Accounts** and create a service account.
4. Open it, select **Keys → Add key → Create new key → JSON**, and download the key.
5. Store that JSON securely on your computer and set its path as `SERVICE_ACCOUNT_JSON` in `.env`.

The service account handles Sheets, Drive, and Slides. Gmail uses a separate user OAuth login with the `gmail.compose` scope so it can create drafts and send messages. No billing account or paid API is needed. When folders or templates are used, share them with the service account's email address and grant the access described below.

## 3. Create and initialize the control-center Sheet

Google service accounts do not have personal Drive storage quota, so create the blank spreadsheet while signed into your own Google account:

1. Create a blank Google Sheet in Google Drive.
2. Share it with the service-account email (the `client_email` value in the service-account JSON) and give it **Editor** access.
3. Copy the spreadsheet ID from its URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) into `GOOGLE_SHEET_ID` in `.env`.
4. Run:

   ```powershell
   python main.py --init
   ```

The script opens that existing blank Sheet and creates/populates the `Students`, `Settings`, and `Unmatched_Files` tabs, including their headers and default settings. It preserves existing data and only adds missing headers or default settings, so `--init` can be safely rerun. The Sheet remains owned by your Google account.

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
| `EMAIL_BODY` | Greeting, course completion message, and closing (for example, `Best regards,`) | Editable text |
| `EMAIL_SIGNATURE_NAME` | `Trisha Agrawal` | Name shown in the styled signature |
| `EMAIL_SIGNATURE_TITLE` | `Vice President, AI and Robotics Center` | Role shown below the name |
| `EMAIL_CC` | Blank | Optional comma-separated CC addresses included on every email |

Email subject and body support `{{Student Name}}` and `{{Course}}`.
The signature name is bold and orange at 14 px, the title is bold, and the signature sits directly below the email closing without an extra blank line. The optional inline logo appears below it. Keep the name and title out of `EMAIL_BODY` to avoid showing them twice.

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

Generated PDFs are kept in `.certificate_staging` locally. If `DRIVE_ARCHIVE_FOLDER_ID` is set, generated PDFs are also uploaded to that Drive folder and `Notes` stores the Drive file reference used by `--send`. The service account needs editor access to the archive folder. The control-center Sheet stays in the Google Drive account that created it.

## 5. Gmail API OAuth

1. In Google Cloud Console, make sure **Gmail API** is enabled for the project.
2. Open **Google Auth Platform** and configure the OAuth consent screen. If the app is in **Testing** mode, add the Gmail account you will use as a test user. Add both the Gmail API `gmail.compose` and `gmail.settings.sharing` scopes under **Data Access**; drafting uses `gmail.compose`, while sending needs `gmail.settings.sharing` to temporarily change and restore the non-primary Send mail as alias name.
3. Under **Google Auth Platform → Clients**, create an OAuth client with application type **Desktop app**.
4. Download the client JSON and save it locally. Set `OAUTH_CREDENTIALS_JSON` to that file's path in `.env`.
5. Set `GMAIL_SENDER` to the same account you plan to authorize. Set `GMAIL_SENDER_NAME` in `.env` to the certificate sender name (the example uses `AI and Robotics Center (AIRC)`). `--send` temporarily applies this name to the matching Gmail **Send mail as** alias and restores that alias's previous name after each send. The Settings tab's `EMAIL_SIGNATURE_NAME` and `EMAIL_SIGNATURE_TITLE` control the sign-off inside the message, not the From name. To copy recipients on every message, enter comma-separated addresses in `EMAIL_CC` in the Settings tab.
6. To show a logo beneath the email body/sign-off, set `EMAIL_LOGO_PATH` in `.env` to a local PNG, JPEG, or GIF file. The HTML version embeds the image inline at 140 pixels wide (responsive on smaller screens); it is not sent as a separate attachment.
7. The first `--draft` or `--send` run opens a browser for Google sign-in and consent. The script saves a refreshable OAuth token at `OAUTH_TOKEN_JSON`; later runs reuse it and refresh access when needed. `--send` requires the additional `gmail.settings.sharing` scope to temporarily change the non-primary sender alias name. If Gmail rejects the saved token for this scope, the script requests fresh consent before processing any recipients. If Google still denies access, check the saved Data Access settings and ask your Workspace administrator whether the scope is allowed; no certificates are sent.

Do not upload or share the OAuth client JSON or token file. Both are excluded by `.gitignore`. A university Google Workspace administrator may restrict OAuth apps or Gmail scopes; if authorization is blocked, ask the administrator to allow this app rather than using SMTP or an App Password.

## 6. Stage, approve, send

Stage certificates:

```powershell
python main.py --stage
```

Staging never sends email. It changes matched/generated rows to `Pending Approval` when the human-in-the-loop setting is `TRUE`; change a row's status to exactly `Approved` after reviewing it. If the setting is `FALSE`, stage writes `Ready to Send`.

To preview the fully composed message in Gmail without sending:

```powershell
python main.py --draft
```

Type `DRAFT` when prompted. Only staged rows with `Status` exactly `Approved` are included. Drafting does not change the approval status or send an email. The draft ID is stored in the row's `Notes`. Running `--draft` again updates that same Gmail draft using the latest `EMAIL_BODY`, subject, signature, CC, and logo from the Sheet and `.env`; it does not create duplicates. Updating replaces any manual edits made directly in that Gmail draft, so make final edits in Gmail after the last `--draft` run.

Drafts created by an earlier version for rows that are not approved are left untouched in Gmail, but will not be updated or sent by `--draft`. Delete any such older drafts manually if you no longer need them.

Send eligible staged certificates:

```powershell
python main.py --send
```

The script lists the recipients and asks for the exact word `SEND`. It sends nothing unless this confirmation is entered and the status rule above is satisfied. If you created a Gmail draft for a row, `--send` sends that draft (including edits you made in Gmail); otherwise it composes and sends the message directly. Certificates are attached as PDFs with a clean `{Student Name}_Certificate.pdf` filename. A successful send records `Sent` and a UTC timestamp. Failed sends are recorded as `Error` with the staged-file reference preserved in `Notes`; after fixing the issue, explicitly set the status back to `Approved` (HITL on) or `Ready to Send` (HITL off) before retrying with `--send`. If sending succeeds but Gmail fails to restore the previous sender name, the row remains `Sent`, `Notes` records `sender_name_restore_error`, and the CLI warns you to restore the name in Gmail settings.

## Troubleshooting

- **Permission denied:** Share the Sheet/source/template/archive folder with the service-account email. The Gmail sender address is not the service account.
- **OCR/Poppler error:** Install Tesseract and Poppler and confirm their executables are on `PATH`.
- **Local Office conversion error:** Install LibreOffice and ensure `soffice` is available. `docx2pdf` needs Microsoft Word on supported systems.
- **Gmail authorization error:** Confirm Gmail API is enabled, the correct account is an OAuth test user if the app is in Testing, and Workspace policy permits `gmail.compose` and `gmail.settings.sharing`. The script requests fresh consent if Gmail rejects the saved token for sender settings.
- **No students staged/sent:** Confirm student `Status` is blank or `Pending` before staging. For sending, verify each row's status follows the current `HUMAN_IN_THE_LOOP` setting and that `Notes` contains staged certificate metadata.
