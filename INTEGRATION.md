# Adding verifiable QR credentials to Certificate Automation Control Center

New pieces:

- `src/cert_dispatch/credentials.py`: drop into your package as-is.
- `verify-site/index.html`: the public verification page (host free on GitHub Pages).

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
    "VERIFY_BASE_URL": "https://<your-github-user>.github.io/airc-verify",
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

## 4. New command: `cert-dispatch publish-registry` (`cli.py`)

```python
from pathlib import Path
from .credentials import build_registry

def cmd_publish_registry(args, sheets):
    rows = sheets.read_students()            # your existing reader
    out = Path(os.getenv("VERIFY_SITE_DIR", "verify-site")) / "registry.json"
    n = build_registry(rows, out)
    print(f"Wrote {n} issued credentials to {out}. Commit and push to publish.")
```

Only `Sent` and `Revoked` rows are published, so a QR scans as valid only after the certificate has actually been emailed. Run it after each `send`.

## 5. Host the verification page free on GitHub Pages

1. Create a public repo (e.g. `airc-verify`) and copy `verify-site/index.html` and `verify-site/airc-alternate.png` into it.
2. Set `VERIFY_SITE_DIR` in `.env` to that repo's local folder, then run `cert-dispatch publish-registry`.
3. Commit and push the page, logo image, and generated `registry.json`. In the repo, go to **Settings → Pages**, choose **Deploy from branch → main / root**.
4. Put the resulting URL in `VERIFY_BASE_URL`. You can also point a subdomain like `verify.airc.edu` at it for free.

## Privacy, by design

- **High-entropy IDs.** New IDs use a 26-character random suffix (`ARC-2026-<26 chars>`, about 130 bits), making guessing infeasible. Previously issued IDs are kept unchanged so printed certificates continue to verify.
- **Transparent QR images.** QR modules default to white for dark designs; set the `QR_COLOR` Sheet setting to `BLACK` for light designs. The QR background remains transparent.
- **No student details in the public registry.** `registry.json` is keyed by SHA-256 hashes and publishes only `valid` or `revoked` status. It never contains names, workshops, issue dates, or contact details.
- **No holder identification.** The page verifies that an ID was issued, but the verifier must confirm the holder's identity separately. Legacy short IDs may still reveal validity status if guessed, but no personal details are exposed.
- **ID stays out of server logs.** The ID travels in the URL `#fragment`, which browsers never send to the server.
- **QR codes are generated locally.** No third-party QR service sees student data.

Confirm that publishing credential validity status on a public verification page fits your institution's privacy rules. Holder identity is not published and must be confirmed separately.
