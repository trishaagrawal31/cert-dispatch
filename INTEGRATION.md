# Adding verifiable QR credentials to Certificate Automation Control Center

Integration notes:

- `src/cert_dispatch/credentials.py`: local credential ID and QR generation.
- `verification-site/`: the standalone Vercel project with the public page and Neon API.

## 1. Dependencies

Add to `requirements.txt` and `pyproject.toml`:

```text
qrcode[pil]>=7.4
reportlab>=4.0
```

(`pypdf` is already a dependency.)

## 2. Sheet changes (`models.py`)

Add two columns to the `Students` header list, after `Notes` so existing data doesn't shift:

```python
STUDENT_HEADERS = [
    "Student Name", "Email", "Course", "Status", "Matched File",
    "Match Score", "Timestamp", "Notes",
    "Credential ID", "Verify URL",          # new
]
```

Add default settings (`cert-dispatch init` will add only the missing ones):

```python
DEFAULT_SETTINGS.update({
    "CREDENTIALS_ENABLED": "TRUE",
    "CREDENTIAL_PREFIX": "ARC",
    "VERIFY_BASE_URL": "https://cert-dispatch.vercel.app",
    # Where the transparent QR placement area goes, in mm from the page's bottom-left.
    # These defaults sit over the QR spot on the A4-landscape design.
    "QR_X_MM": "221.5",
    "QR_Y_MM": "20.5",
    "QR_SIZE_MM": "17",
    "QR_COLOR": "WHITE",
})
```

Also allow `Revoked` as a status. It's never staged, drafted or sent. It only marks a certificate as revoked on the verification page.

## 3. Assign the ID and stamp the QR during `stage` (`certificates.py`)

Call this right after a row's PDF is matched or generated and before you write `Pending Approval` / `Ready to Send`. It works for every workflow (Canva, local Office, matched existing PDFs), because it stamps the finished PDF instead of the template.

```python
from .credentials import new_credential_id, verify_url, stamp_pdf

def attach_credential(row, pdf_path, settings, all_rows):
    if settings.get("CREDENTIALS_ENABLED", "TRUE").upper() != "TRUE":
        return
    cid = row.get("Credential ID") or new_credential_id(
        settings["CREDENTIAL_PREFIX"],
        (r.get("Credential ID", "") for r in all_rows),
    )
    url = verify_url(settings["VERIFY_BASE_URL"], cid)
    stamp_pdf(
        pdf_path, pdf_path, url,
        x_mm=float(settings["QR_X_MM"]),
        y_mm=float(settings["QR_Y_MM"]),
        size_mm=float(settings["QR_SIZE_MM"]),
        qr_color=settings.get("QR_COLOR", "WHITE"),
    )
    row["Credential ID"] = cid
    row["Verify URL"] = url
```

Notes:

- **Re-staging keeps the same ID.** An existing `Credential ID` is reused, so a fixed certificate never gets a second credential.
- **Generate the ID before rendering.** If you want the ID printed as text (the "Credential ID" line on the design), call `new_credential_id` before rendering and pass it in:
  - **Canva:** in Bulk Create, add a text field named `CREDENTIAL_ID` on the ID line, and send it alongside `STUDENT_NAME` in your Autofill data.
  - **Local .pptx/.docx:** put a `{{Credential ID}}` placeholder in the template and replace it alongside `{{Student Name}}`.
- **Image certificates** (PNG/JPEG in `MATCH_EXISTING`) need converting to PDF before stamping. Pillow's `img.convert("RGB").save(path, "PDF")` works.
- **Drive archive copies:** upload *after* stamping, so the archived PDF has the QR too.

## 4. Host the verification page and API on Vercel

Copy the contents of `verification-site/` into a separate GitHub repository.
Import that repository into Vercel using the **Other** framework preset and
leave its Root Directory at the repository root. Vercel serves `index.html` and
deploys `api/verify.js` at `/api/verify`. Run `verification-site/schema.sql` in
Neon as the database owner, then configure Vercel's
Production `DATABASE_URL` with the restricted read-only role connection string
created by that script. Do not expose the database URL in browser code.

Set the `VERIFY_BASE_URL` value in the Google Sheet to the Vercel production
URL (change the default if your Vercel project uses a different domain). The
browser hashes the credential ID and sends only that hash to the API;
the API looks it up in Neon's `cert_dispatch_public_credentials` view. No
registry generation or redeployment is needed after a send or revocation.

## Privacy, by design

- **High-entropy IDs.** New IDs use a 26-character random suffix (`ARC-2026-<26 chars>`, about 130 bits), making guessing infeasible. Previously issued IDs are kept unchanged so printed certificates continue to verify.
- **Transparent QR images.** QR modules default to white for dark designs; set the `QR_COLOR` Sheet setting to `BLACK` for light designs. The QR background remains transparent.
- **No student details in the public response.** Only a SHA-256 hash is sent to the API, which returns `valid`, `revoked`, or `not_found`; it never returns names, workshops, issue dates, or contact details.
- **No holder identification.** The page verifies that an ID was issued, but the verifier must confirm the holder's identity separately. Legacy short IDs may still reveal validity status if guessed, but no personal details are exposed.
- **ID stays out of server logs.** The ID travels in the URL `#fragment`, which browsers never send to the server.
- **QR codes are generated locally.** No third-party QR service sees student data.

Confirm that publishing credential validity status on a public verification page fits your institution's privacy rules. Holder identity is not published and must be confirmed separately.
