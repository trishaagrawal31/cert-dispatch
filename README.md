# Certificate Automation Control Center

A local Python tool that stages certificates, reads student records and settings from Google Sheets, and sends approved certificates through Gmail. It can generate certificates from a Canva Pro design or a local Office template.

## Safety: approval is required before email

- `stage` only matches or generates certificates; it never sends email.
- `draft` creates or refreshes Gmail drafts for staged rows with `Status` exactly `Approved`; it never sends them.
- `send` temporarily sets the configured Gmail alias's display name while sending each certificate, then restores its previous name.
- Other mail sent from the same account at that exact time may briefly use the temporary certificate sender name.
- With `HUMAN_IN_THE_LOOP=TRUE` (the default), a student row must have `Status` exactly `Approved` before `send` considers it.
- With `HUMAN_IN_THE_LOOP=FALSE`, only staged rows marked `Ready to Send` or `Approved` can be sent.
- Every send run prints the recipient list and requires typing `SEND` at a final CLI prompt. Any other input sends nothing.
- A successful send changes the row to `Sent`. A failure changes it to `Error` and records the error detail.

Review the staged certificate and recipient before approving. Do not share the control-center Sheet with people who should not be able to approve messages.

## Requirements

- Python 3.10+
- A Google account and a free Google Cloud project
- A Gmail or Google Workspace account permitted to authorize this local app
- A Canva Pro account and Canva Developer app for Canva-based certificate generation
- Tesseract OCR and Poppler for scanned PDFs and image certificates
- For local `.pptx`/`.docx` template output as PDF, install free **LibreOffice** and make `soffice` available on `PATH`. For DOCX, `docx2pdf` is also supported where Microsoft Word is already installed.

## Project layout

```text
src/
  cert_dispatch/
    __main__.py         Package command entry point
    certificates.py     Matching, template rendering, and staging
    emailing.py         Gmail messages, drafts, and sending
    google_services.py  Google authentication, Sheets, and Drive
    canva.py            Canva OAuth and Autofill integration
    credentials.py      Credential IDs and QR stamping
    student_archive.py Neon-backed Students row recovery
    cli.py              Command dispatch
    config.py           CLI arguments and local configuration
    models.py           Shared data structures and defaults
    utils.py            Shared helpers
verification-site/       Standalone Vercel project for public verification
  index.html             Public credential verification page
  api/verify.js          Vercel endpoint that checks credential status in Neon
  api/verify.test.js     Focused endpoint tests
  schema.sql             Neon setup for the public verification view
  airc-alternate.png     Dark-theme logo and favicon
  Logo.png               Light-theme logo and favicon
  favicon-dark.png       Cropped high-contrast dark favicon
  favicon-light.png      Cropped high-contrast light favicon
  package.json            Site runtime dependency and test command
  package-lock.json       Locked Vercel runtime dependency
  README.md               Standalone deployment instructions
tests/                  Automated unit tests
pyproject.toml          Package metadata and CLI entry point
requirements.txt        Runtime dependencies
```

After installing the project, use concise commands such as `cert-dispatch draft`
and `cert-dispatch stage`. You can also use
`python -m cert_dispatch draft`. The legacy `--draft`, `--stage`,
and `--delete-drafts` forms remain supported.

Run the test suite from the project directory:

```powershell
python -m unittest discover -s tests -v
```

## 1. Install

From the project directory in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
Copy-Item .env.example .env
```

Edit `.env` and set `SERVICE_ACCOUNT_JSON` to the path of your downloaded key. Create a blank Google Sheet in your own Drive, share it with the service account as an editor, and put its ID in `GOOGLE_SHEET_ID` before running `cert-dispatch init`. Fill in `GMAIL_SENDER` and customize `GMAIL_SENDER_NAME` for the email's visible sender. Keep `.env`, API client secrets, and token files private; never commit them.

## 2. Create the free Google Cloud service account

1. In [Google Cloud Console](https://console.cloud.google.com/), create or select a project.
2. Under **APIs & Services → Library**, enable **Google Sheets API**, **Google Drive API**, and **Gmail API**.
3. Go to **IAM & Admin → Service Accounts** and create a service account.
4. Open it, select **Keys → Add key → Create new key → JSON**, and download the key.
5. Store that JSON securely on your computer and set its path as `SERVICE_ACCOUNT_JSON` in `.env`.

The service account handles Sheets and Drive. Canva and Gmail use separate user OAuth logins. The Google APIs do not require a billing account. When Google Drive folders are used, share them with the service account's email address and grant the access described below.

## 3. Create and initialize the control-center Sheet

Google service accounts do not have personal Drive storage quota, so create the blank spreadsheet while signed into your own Google account:

1. Create a blank Google Sheet in Google Drive.
2. Share it with the service-account email (the `client_email` value in the service-account JSON) and give it **Editor** access.
3. Copy the spreadsheet ID from its URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) into `GOOGLE_SHEET_ID` in `.env`.
4. Run:

   ```powershell
   cert-dispatch init
   ```

The script opens that existing blank Sheet and creates/populates the `Students`, `Settings`, and `Unmatched_Files` tabs, including their headers and default settings. It preserves existing data and only adds missing headers or default settings, so `cert-dispatch init` can be safely rerun. The Sheet remains owned by your Google account.

The `Students` tab has these columns:

```text
Student Name | Email | Course | Status | Matched File | Match Score | Timestamp | Notes | Credential ID | Verify URL | Record ID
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
| `CREDENTIALS_ENABLED` | `TRUE` | `TRUE`, `FALSE` |
| `CREDENTIAL_PREFIX` | `ARC` | Prefix for generated credential IDs |
| `VERIFY_BASE_URL` | Set this to your Vercel production URL | Public verification site URL |
| `QR_X_MM` | `221.5` | QR placement area's left-edge anchor in mm from the page's left edge |
| `QR_Y_MM` | `20.5` | QR placement area's lower-edge anchor; Canva uses the page's top edge, local PDFs use the bottom edge |
| `QR_SIZE_MM` | `17` | QR image size in mm |
| `QR_COLOR` | `WHITE` | QR foreground color: `WHITE` for dark designs or `BLACK` for light designs; background stays transparent |

Email subject and body support `{{Student Name}}` and `{{Course}}`.
At the start of `EMAIL_BODY`, a `Hi`, `Hello`, or `Dear {{Student Name}}` salutation uses only the student's first name. Other `{{Student Name}}` placeholders, including in the subject, keep the full name.
The signature name is bold and orange at 14 px, the title is bold, and the signature sits directly below the email closing without an extra blank line. The optional inline logo appears below it. Keep the name and title out of `EMAIL_BODY` to avoid showing them twice.

## Neon row recovery

The Students tab is automatically backed up to a Neon PostgreSQL database before
`stage`, `draft`, and `send` process its rows. Create a Neon project, copy its
PostgreSQL connection string into `DATABASE_URL` in your local `.env`, then run
`cert-dispatch init` if you have not already. The app creates its archive table
automatically. `init` itself does not require a database. The Vercel verification
endpoint also reads Neon, using a restricted read-only role and the public
credential view described in `verification-site/schema.sql`.

Each student row has a stable `Record ID`. The archive keeps a full row snapshot,
including custom columns, and automatically appends rows that exist in the
archive but have been deleted from the Sheet. It also fills missing IDs on
existing rows. If Neon cannot be reached, row-processing commands stop instead
of proceeding without recovery. Duplicate or malformed IDs also stop processing
so the archive cannot silently merge different students. Rows deleted before
the first successful archive cannot be recovered by this feature; use Google
Sheets version history for those.

The archive contains personal information from the entire row, including names,
email addresses, notes, and custom columns. Restrict access to the Neon project
and keep `DATABASE_URL` private. Restored rows retain their exact prior status:
an `Approved` row may again be eligible for drafting or sending, but the normal
send safeguards remain in effect, including the typed `SEND` confirmation.

## 4. Configure certificate sources

### Match unlabeled existing certificates

Set `WORKFLOW_MODE` to `MATCH_EXISTING`.

- **Drive:** Keep `SOURCE_LOCATION` as `DRIVE`, set `DRIVE_EXISTING_CERTS_FOLDER_ID` to the folder ID from its URL, and share the folder with the service account as a viewer.
- **Local:** Set `SOURCE_LOCATION` to `LOCAL` and `LOCAL_EXISTING_CERTS_FOLDER` to a folder path. Local scanning includes nested folders.

The source folder may contain PDF, BMP, JPEG, PNG, TIFF, or WebP files. Drive collection is non-recursive and downloads into a temporary directory, which is cleaned after staging. Matched Drive files are fetched again at send time. Match threshold is 90; ambiguous ties are left unmatched. Unmatched file names, extracted-text previews, and timestamps are recorded in `Unmatched_Files`.

Digital PDF text is extracted with `pypdf`. If it contains fewer than 10 characters, the tool uses OCR. Scanned PDFs require both **Tesseract OCR** and **Poppler** installed locally and available on `PATH`. Images use Tesseract directly.

### Generate from a template

Set `WORKFLOW_MODE` to `GENERATE_TEMPLATE`.

- **Canva:** Set `SOURCE_LOCATION` to `DRIVE` and configure the Canva API and design below. The app fills the Canva design, exports page 1 as a PDF, downloads it locally, then uploads it to the Google Drive archive folder.
- **Local:** Set `SOURCE_LOCATION` to `LOCAL` and `LOCAL_TEMPLATE_PATH` to a `.pptx` or `.docx` template.

#### Canva setup

1. In Canva, create a single-page certificate design. In the editor, open **Apps → Bulk Create → Labels** and add one text data field named exactly `STUDENT_NAME` to the text element where the student's name should appear. Add an image field named `QR_CODE` and connect it to the QR image frame; the app inserts the QR into that Canva field, and staging stops with an error if Canva does not report it. You may add a text field named `CREDENTIAL_ID` to print the ID. Align the QR frame with the configured QR placement anchor; Canva's Y anchor is measured from the page top and is converted to PDF coordinates for the clickable link. After export the app adds only the clickable link annotation, not another QR image. Do not add a `COURSE` field if the certificate should not include a course.
2. Enable multi-factor authentication on your Canva account. In the [Canva Developer Portal](https://www.canva.com/developers/), create a Canva REST API app for Canva for your platform using user OAuth (not a service app). For an individual Canva Pro account, use a public app; private apps require an Enterprise team. Enable these scopes: `design:content:read`, `design:content:write`, `design:meta:read`, `asset:read`, and `asset:write`.
3. Add this redirect URL to the app's OAuth settings: `http://127.0.0.1:8765/callback`.
4. Put the app's client ID and client secret in `.env` as `CANVA_CLIENT_ID` and `CANVA_CLIENT_SECRET`. Set `CANVA_REDIRECT_URI` to the same redirect URL. Copy the design ID from the Canva design URL into `CANVA_DESIGN_ID`.
5. Set `DRIVE_ARCHIVE_FOLDER_ID` to a folder inside a Shared Drive and add the Google service account as a **Contributor** or higher. Service accounts have no storage quota for uploads to personal My Drive folders, so sharing a My Drive folder with the service account is not sufficient. The Canva-generated PDF is uploaded to the Shared Drive and its Drive ID is recorded in the student row.

The first Canva-based `stage` run opens a browser for Canva authorization and saves a refreshable token to `CANVA_TOKEN_JSON` (default `canva-token.json`). Canva Pro supports the design Autofill API used here. Canva creates a personalized design in your Canva account for each student; the app downloads its PDF to `.certificate_staging` and uploads that PDF to Google Drive. The generated Canva designs remain in Canva. When credentials are enabled, the app also sends the credential ID and (when `QR_CODE` exists) a locally generated QR image asset to Canva; the QR contains the verification URL. No student email addresses are sent. Confirm that sharing these credential details with Canva is permitted by your institution's privacy requirements. If you add either asset scope after previously authorizing, delete the file specified by `CANVA_TOKEN_JSON` (default `canva-token.json`) and run a Canva-based `stage` again to authorize both asset scopes. Keep the client secret and token file private.

Local Office files use the literal placeholders `{{Student Name}}` and `{{Course}}`. With credentials enabled, `{{Credential ID}}` is also replaced when present. They are edited with `python-pptx`/`python-docx` and converted using LibreOffice; DOCX can alternatively use `docx2pdf` if Microsoft Word is installed.

Generated PDFs are kept in `.certificate_staging` locally. Canva generation requires `DRIVE_ARCHIVE_FOLDER_ID`; local Office generation uploads PDFs there when it is set. Any Drive archive folder used for uploads must be in a Shared Drive accessible to the service account. `Notes` stores the Drive file reference used by `send`. The control-center Sheet stays in the Google Drive account that created it.

## 5. Gmail API OAuth

1. In Google Cloud Console, make sure **Gmail API** is enabled for the project.
2. Open **Google Auth Platform** and configure the OAuth consent screen. If the app is in **Testing** mode, add the Gmail account you will use as a test user. Add the Gmail API `gmail.compose` scope under **Data Access** for creating, updating, and sending drafts.
3. Under **Google Auth Platform → Clients**, create an OAuth client with application type **Desktop app**.
4. Download the client JSON and save it locally. Set `OAUTH_CREDENTIALS_JSON` to that file's path in `.env`.
5. Set `GMAIL_SENDER` to the AIRC alias address configured in Gmail **Send mail as** (not the account's personal/default address). Set `GMAIL_SENDER_NAME` to the name already configured for that alias; the example uses `AI & Robotics Center (AIRC)`. The program sends from this alias without changing Gmail's sender settings. The Settings tab's `EMAIL_SIGNATURE_NAME` and `EMAIL_SIGNATURE_TITLE` control the sign-off inside the message, not the From name. To copy recipients on every message, enter comma-separated addresses in `EMAIL_CC` in the Settings tab.
6. To show a logo beneath the email body/sign-off, set `EMAIL_LOGO_PATH` in `.env` to a local PNG, JPEG, or GIF file. The HTML version embeds the image inline at 140 pixels wide (responsive on smaller screens); it is not sent as a separate attachment.
7. The first `draft` or `send` command opens a browser for Google sign-in and consent. The script saves a refreshable OAuth token at `OAUTH_TOKEN_JSON`; later runs reuse it and refresh access when needed. The `gmail.compose` scope is used for both drafts and sending. No Gmail settings scope is needed because the alias is preconfigured in Gmail.

Do not upload or share the OAuth client JSON or token file. Both are excluded by `.gitignore`. A university Google Workspace administrator may restrict OAuth apps or Gmail scopes; if authorization is blocked, ask the administrator to allow this app rather than using SMTP or an App Password.

## 6. Stage, approve, send

Stage certificates:

```powershell
cert-dispatch stage
```

Staging never sends email. It changes matched/generated rows to `Pending Approval` when the human-in-the-loop setting is `TRUE`; change a row's status to exactly `Approved` after reviewing it. If the setting is `FALSE`, stage writes `Ready to Send`.

To preview the fully composed message in Gmail without sending:

```powershell
cert-dispatch draft
```

Only staged rows with `Status` exactly `Approved` are included. Drafting does not change the approval status or send an email. The draft ID is stored in the row's `Notes`. Running `cert-dispatch draft` again updates that same Gmail draft using the latest `EMAIL_BODY`, subject, signature, CC, and logo from the Sheet and `.env`; it does not create duplicates. Updating replaces any manual edits made directly in that Gmail draft, so make final edits in Gmail after the last draft run.

Drafts created by an earlier version for rows that are not approved are left untouched by the `draft` command. If their IDs are still recorded in the Sheet, `delete-drafts` can remove them too; delete any older untracked drafts manually.

If the email body or signature needs correction and you want to discard all system-created drafts, run:

```powershell
cert-dispatch delete-drafts
```

The command only targets Gmail draft IDs recorded in the Sheet's `Students` and `Sent Log` Notes. It lists the affected recipients and requires typing `DELETE DRAFTS`; cancelling leaves everything unchanged. After deletion, fix the email text in the Settings tab, then run `cert-dispatch draft` again to create fresh drafts. Untracked Gmail drafts are never searched or deleted.

Send eligible staged certificates:

```powershell
cert-dispatch send
```

The script lists the recipients and asks for the exact word `SEND`. It sends nothing unless this confirmation is entered and the status rule above is satisfied. If you created a Gmail draft for a row, `send` sends that draft (including edits you made in Gmail); otherwise it composes and sends the message directly. Certificates are attached as PDFs with a clean `{Student Name}_Certificate.pdf` filename. A successful send is added to the `Sent Log` tab with its `Sent` status and UTC timestamp, then removed from `Students`. The app retains log entries; only change a logged row's `Status` to `Revoked` when revoking a certificate. Failed sends remain in `Students` as `Error` with the staged-file reference preserved in `Notes`; after fixing the issue, explicitly set the status back to `Approved` (HITL on) or `Ready to Send` (HITL off) before retrying with `send`.

## 7. Verifiable credentials

With `CREDENTIALS_ENABLED=TRUE`, staging assigns each certificate a reusable ID and stores its verification URL in the student row. Canva-generated certificates receive the QR through the Canva `QR_CODE` image field; after Canva exports the PDF, the app adds only an invisible clickable link annotation over the QR, without drawing another QR. Local Office and matched-file workflows continue to stamp a QR and clickable PDF link. QR backgrounds are transparent; `QR_COLOR` defaults to white for dark designs and can be set to black for light designs. The QR remains scannable on phones.

Canva Autofill accepts image and text data, but this integration has no per-student hyperlink field. A link can be added manually in Canva, but it would be static across generated certificates. The app adds the unique per-student clickable link to the exported PDF; this does not change the Canva design itself.

Deploy this repository in Vercel with the **Other** framework preset and set
the Root Directory to `verification-site`. Set the Vercel project's
`DATABASE_URL` to the Neon connection string for the restricted verification
reader role described in `verification-site/schema.sql` (do not use the local
app's database-owner connection string). Run that SQL once in Neon as the
database owner to create the public view and grant the reader role access. Add
`DATABASE_URL` in Vercel's Production environment and redeploy after setting it.

Set `VERIFY_BASE_URL` in the Google Sheet's `Settings` tab to the exact Vercel
production URL shown in the Vercel project (for example,
`https://your-project.vercel.app`). The public page hashes the entered
credential ID in the browser and sends only that hash to the site's
`/api/verify`. The endpoint returns only `valid`, `revoked`, or `not_found`; the Neon view excludes
student details and only includes sent or revoked credentials. Verification is
live from Neon, so no registry file needs to be generated or pushed after sends
or revocations.

New credential IDs use a 16-character random suffix (about 80 bits of entropy) and no year, for example `ARC-7K3QX9M2V8HJ4PWT`. Existing IDs are reused when restaging so that already-issued certificates remain valid; previously generated IDs are not shortened or changed. To revoke a sent credential, change its `Sent Log` row `Status` to exactly `Revoked`; Neon-backed verification reflects the change immediately. Revoked rows are not staged, drafted, or sent. Existing `Students` rows marked `Revoked` are transferred to `Sent Log` on the next command. The public site reveals only whether an ID is valid or revoked; verify the holder's identity separately. Existing rows already marked `Sent` when the Sent Log feature is added are left in `Students`; future successful sends go to `Sent Log`.

## Troubleshooting

- **Drive archive upload error:** Put the archive folder in a Shared Drive and add the service account as a Contributor or higher. Service accounts cannot upload into personal My Drive storage because they have no storage quota.
- **Permission denied:** Share the Sheet/source folder with the service-account email. The Gmail sender address is not the service account.
- **OCR/Poppler error:** Install Tesseract and Poppler and confirm their executables are on `PATH`.
- **Local Office conversion error:** Install LibreOffice and ensure `soffice` is available. `docx2pdf` needs Microsoft Word on supported systems.
- **Gmail authorization error:** Confirm Gmail API is enabled, the correct account is an OAuth test user if the app is in Testing, and Workspace policy permits `gmail.compose`.
- **Gmail draft not found (404):** The draft may have been deleted or already sent outside this tool. Check Gmail's Sent folder first to avoid a duplicate. If it was not sent, set the row's `Status` back to `Approved`, run `cert-dispatch draft` to recreate the missing draft, then run `cert-dispatch send`.
- **No students staged/sent:** Confirm student `Status` is blank or `Pending` before staging. For sending, verify each row's status follows the current `HUMAN_IN_THE_LOOP` setting and that `Notes` contains staged certificate metadata.
