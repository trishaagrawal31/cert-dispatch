from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid
from io import BytesIO
from pathlib import Path
from typing import Any, Generator, Iterator, Sequence

import gspread
import pytesseract
from dotenv import load_dotenv, set_key
from docx2pdf import convert as convert_docx_to_pdf
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from pdf2image import convert_from_path
from pypdf import PdfReader
from thefuzz import fuzz

try:
    from docx import Document
except ImportError:  # python-docx is installed as docx2pdf's dependency on some platforms.
    Document = None

try:
    from pptx import Presentation
except ImportError:
    Presentation = None


STUDENTS_HEADERS = (
    "Student Name",
    "Email",
    "Course",
    "Status",
    "Matched File",
    "Match Score",
    "Timestamp",
    "Notes",
)
UNMATCHED_HEADERS = ("File Name", "Extracted Text Preview", "Timestamp")
DEFAULT_SETTINGS = (
    ("WORKFLOW_MODE", "MATCH_EXISTING"),
    ("SOURCE_LOCATION", "DRIVE"),
    ("HUMAN_IN_THE_LOOP", "TRUE"),
    ("EMAIL_SUBJECT", "Congratulations {{Student Name}}! Your Certificate is Ready"),
    (
        "EMAIL_BODY",
        "Hi {{Student Name}},\n\n"
        "Congratulations on completing {{Course}}! Please find your certificate attached.\n\n"
        "Best regards,",
    ),
    ("EMAIL_SIGNATURE_NAME", "Trisha Agrawal"),
    ("EMAIL_SIGNATURE_TITLE", "Vice President, AI and Robotics Center"),
    ("EMAIL_CC", ""),
)
SUPPORTED_CERTIFICATES = {".pdf", ".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
MATCH_THRESHOLD = 90
STAGING_FOLDER = Path(".certificate_staging")
GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/presentations",
)
GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.compose",)
GMAIL_SETTINGS_SCOPE = "https://www.googleapis.com/auth/gmail.settings.sharing"
DEFAULT_GMAIL_SENDER_NAME = "AI and Robotics Center (AIRC)"


@dataclass(frozen=True)
class Student:
    row_number: int
    values: dict[str, str]

    @property
    def name(self) -> str:
        return self.values["student name"]

    @property
    def email(self) -> str:
        return self.values["email"]

    @property
    def course(self) -> str:
        return self.values["course"]

    @property
    def status(self) -> str:
        return self.values["status"]


@dataclass(frozen=True)
class CertificateFile:
    path: Path
    display_name: str
    drive_file_id: str = ""


@dataclass
class Services:
    spreadsheet: gspread.Spreadsheet
    drive: Any
    slides: Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stage student certificates and send only after the configured approval checks."
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--init", action="store_true", help="Initialize the existing control-center Sheet.")
    actions.add_argument("--stage", action="store_true", help="Match or generate certificates; never sends email.")
    actions.add_argument("--draft", action="store_true", help="Create Gmail drafts for staged certificates without sending.")
    actions.add_argument("--send", action="store_true", help="Send eligible staged certificates after confirmation.")
    return parser.parse_args()


def _env_path() -> Path:
    return Path(__file__).resolve().with_name(".env")


def _load_env() -> None:
    load_dotenv(_env_path(), override=True)


def _env_value(key: str) -> str:
    return os.getenv(key, "").strip()


def _save_sheet_id(sheet_id: str) -> None:
    env_path = _env_path()
    if not env_path.exists():
        env_path.write_text("", encoding="utf-8")
    set_key(str(env_path), "GOOGLE_SHEET_ID", sheet_id)
    os.environ["GOOGLE_SHEET_ID"] = sheet_id


def authenticate() -> tuple[gspread.Client, Any, Any]:
    key_path = Path(_env_value("SERVICE_ACCOUNT_JSON")).expanduser()
    if not key_path.is_file():
        raise FileNotFoundError(
            "SERVICE_ACCOUNT_JSON must point to an existing Google service-account JSON key."
        )
    credentials = Credentials.from_service_account_file(str(key_path), scopes=GOOGLE_SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    return (
        gspread.authorize(credentials),
        build("drive", "v3", credentials=credentials, cache_discovery=False),
        build("slides", "v1", credentials=credentials, cache_discovery=False),
    )


def authenticate_gmail(
    scopes: Sequence[str] = GMAIL_SCOPES,
    *,
    force_reauth: bool = False,
) -> Any:
    oauth_credentials_path = Path(
        _env_value("OAUTH_CREDENTIALS_JSON") or "oauth-credentials.json"
    ).expanduser()
    token_path = Path(_env_value("OAUTH_TOKEN_JSON") or "token.json").expanduser()
    credentials = None
    granted_scopes: set[str] = set()
    if not force_reauth and token_path.is_file():
        token_data = json.loads(token_path.read_text(encoding="utf-8"))
        if "granted_scopes" in token_data:
            saved_scopes = _scope_set(token_data["granted_scopes"])
        else:
            saved_scopes = _scope_set(token_data.get("scopes", []))
            if GMAIL_SETTINGS_SCOPE in scopes:
                saved_scopes.discard(GMAIL_SETTINGS_SCOPE)
        if set(scopes).issubset(saved_scopes):
            credentials = OAuthCredentials.from_authorized_user_file(
                str(token_path),
                scopes=scopes,
            )
            granted_scopes = saved_scopes

    if credentials is None or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            if not oauth_credentials_path.is_file():
                raise FileNotFoundError(
                    "OAUTH_CREDENTIALS_JSON must point to the downloaded Desktop OAuth client JSON."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(oauth_credentials_path),
                scopes=scopes,
            )
            credentials = flow.run_local_server(port=0, prompt="consent")
            granted_scopes = _scope_set(credentials.granted_scopes) or set(scopes)
            missing_scopes = set(scopes) - granted_scopes
            if missing_scopes:
                missing = ", ".join(sorted(missing_scopes))
                raise RuntimeError(
                    f"Google did not grant the required Gmail scope(s): {missing}. "
                    "Add them under Google Auth Platform > Data Access and authorize again. "
                    "A Workspace administrator may also block these scopes."
                )

        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_data = json.loads(credentials.to_json())
        token_data["granted_scopes"] = sorted(granted_scopes or set(scopes))
        token_path.write_text(json.dumps(token_data, indent=2), encoding="utf-8")

    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def _authenticate_gmail_for_send() -> Any:
    scopes = (*GMAIL_SCOPES, GMAIL_SETTINGS_SCOPE)
    gmail_service = authenticate_gmail(scopes)
    send_as = gmail_service.users().settings().sendAs()
    try:
        send_as.list(userId="me").execute()
    except HttpError as error:
        if error.resp.status != 403 or "insufficientPermissions" not in str(error):
            raise

        print(
            "The saved Gmail authorization was rejected for sender settings. "
            "Requesting fresh consent for gmail.settings.sharing."
        )
        gmail_service = authenticate_gmail(scopes, force_reauth=True)
        try:
            gmail_service.users().settings().sendAs().list(userId="me").execute()
        except HttpError as retry_error:
            if (
                retry_error.resp.status == 403
                and "insufficientPermissions" in str(retry_error)
            ):
                raise RuntimeError(
                    "Google still denies gmail.settings.sharing after fresh consent. "
                    "Confirm the scope is saved under Google Auth Platform > Data Access "
                    "and accepted in the browser. If this is a Workspace account, ask its "
                    "administrator to allow the scope. No certificates were sent."
                ) from retry_error
            raise
    return gmail_service


def _scope_set(scopes: Any) -> set[str]:
    if isinstance(scopes, str):
        return set(scopes.split())
    return set(scopes or ())


def _patch_gmail_sender_name(send_as: Any, sender_email: str, display_name: str) -> None:
    updated = send_as.patch(
        userId="me",
        sendAsEmail=sender_email,
        body={"displayName": display_name},
        fields="sendAsEmail,displayName",
    ).execute()
    if (updated.get("displayName") or "") != display_name:
        raise RuntimeError(
            "Gmail did not apply the requested sender name. A Google Workspace "
            "administrator may have disabled changing the primary sender name."
        )


@contextmanager
def _temporary_gmail_sender_name(
    gmail_service: Any,
    sender_email: str,
    display_name: str,
) -> Generator[None, None, None]:
    send_as = gmail_service.users().settings().sendAs()
    aliases = send_as.list(userId="me").execute().get("sendAs", [])
    alias = next(
        (
            item
            for item in aliases
            if str(item.get("sendAsEmail", "")).casefold() == sender_email.casefold()
        ),
        None,
    )
    if alias is None:
        raise RuntimeError(
            f"GMAIL_SENDER {sender_email!r} is not a configured Gmail Send mail as alias."
        )

    original_name = alias.get("displayName") or ""
    if original_name == display_name:
        yield
        return

    _patch_gmail_sender_name(send_as, sender_email, display_name)
    try:
        yield
    finally:
        _patch_gmail_sender_name(send_as, sender_email, original_name)


def _set_sheet_values(worksheet: gspread.Worksheet, values: list[list[str]]) -> None:
    worksheet.update(values, "A1", value_input_option="RAW")


def _get_or_add_worksheet(
    spreadsheet: gspread.Spreadsheet,
    title: str,
    *,
    rows: int,
    cols: int,
) -> gspread.Worksheet:
    try:
        return spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        if title == "Students":
            worksheets = spreadsheet.worksheets()
            if len(worksheets) == 1 and worksheets[0].title == "Sheet1":
                worksheets[0].update_title(title)
                return worksheets[0]
        return spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)


def _initialize_header(
    worksheet: gspread.Worksheet,
    required_headers: Sequence[str],
) -> None:
    values = worksheet.get_all_values()
    existing_headers = values[0] if values else []
    if not any(value.strip() for value in existing_headers):
        _set_sheet_values(worksheet, [list(required_headers)])
        return

    present = {header.strip().casefold() for header in existing_headers}
    missing = [header for header in required_headers if header.casefold() not in present]
    if missing:
        _set_sheet_values(worksheet, [existing_headers + missing])


def initialize_sheet(client: gspread.Client) -> gspread.Spreadsheet:
    sheet_id = _env_value("GOOGLE_SHEET_ID")
    if not sheet_id:
        raise ValueError(
            "Create a blank Google Sheet in your own Drive, share it with the service-account "
            "email as Editor, and set its ID as GOOGLE_SHEET_ID in .env. Then run --init. "
            "Google service accounts cannot create files in personal Drive storage."
        )

    spreadsheet = client.open_by_key(sheet_id)
    students_sheet = _get_or_add_worksheet(
        spreadsheet,
        "Students",
        rows=1000,
        cols=len(STUDENTS_HEADERS),
    )
    _initialize_header(students_sheet, STUDENTS_HEADERS)

    settings_sheet = _get_or_add_worksheet(spreadsheet, "Settings", rows=20, cols=2)
    settings_values = settings_sheet.get_all_values()
    if not settings_values or not any(value.strip() for value in settings_values[0]):
        _set_sheet_values(
            settings_sheet,
            [["Setting", "Value"], *[list(row) for row in DEFAULT_SETTINGS]],
        )
    else:
        settings_header = {value.strip().casefold(): index for index, value in enumerate(settings_values[0])}
        if not {"setting", "value"}.issubset(settings_header):
            raise ValueError("Settings tab must have 'Setting' and 'Value' columns.")
        configured = {
            row[settings_header["setting"]].strip().upper()
            for row in settings_values[1:]
            if settings_header["setting"] < len(row)
        }
        for key, value in DEFAULT_SETTINGS:
            if key not in configured:
                settings_sheet.append_row([key, value], value_input_option="RAW")

    unmatched_sheet = _get_or_add_worksheet(
        spreadsheet,
        "Unmatched_Files",
        rows=100,
        cols=len(UNMATCHED_HEADERS),
    )
    _initialize_header(unmatched_sheet, UNMATCHED_HEADERS)

    print(f"Initialized control center: https://docs.google.com/spreadsheets/d/{spreadsheet.id}/edit")
    return spreadsheet


def get_services(client: gspread.Client, drive: Any, slides: Any) -> Services:
    sheet_id = _env_value("GOOGLE_SHEET_ID")
    if not sheet_id:
        raise ValueError("GOOGLE_SHEET_ID is empty; initialize the control center first.")
    spreadsheet = client.open_by_key(sheet_id)
    return Services(spreadsheet=spreadsheet, drive=drive, slides=slides)


def load_settings(spreadsheet: gspread.Spreadsheet) -> dict[str, str]:
    try:
        rows = spreadsheet.worksheet("Settings").get_all_values()
    except gspread.WorksheetNotFound as error:
        raise ValueError("The Sheet has no Settings tab; run python main.py --init.") from error
    settings = {key.strip().upper(): value.strip() for key, value, *_ in rows[1:] if key.strip()}
    for key, default in DEFAULT_SETTINGS:
        settings.setdefault(key, default)

    settings["WORKFLOW_MODE"] = settings["WORKFLOW_MODE"].upper()
    settings["SOURCE_LOCATION"] = settings["SOURCE_LOCATION"].upper()
    settings["HUMAN_IN_THE_LOOP"] = settings["HUMAN_IN_THE_LOOP"].upper()
    if settings["WORKFLOW_MODE"] not in {"MATCH_EXISTING", "GENERATE_TEMPLATE"}:
        raise ValueError("Settings.WORKFLOW_MODE must be MATCH_EXISTING or GENERATE_TEMPLATE.")
    if settings["SOURCE_LOCATION"] not in {"DRIVE", "LOCAL"}:
        raise ValueError("Settings.SOURCE_LOCATION must be DRIVE or LOCAL.")
    if settings["HUMAN_IN_THE_LOOP"] not in {"TRUE", "FALSE"}:
        raise ValueError("Settings.HUMAN_IN_THE_LOOP must be TRUE or FALSE.")
    return settings


def load_students(spreadsheet: gspread.Spreadsheet) -> tuple[gspread.Worksheet, list[list[str]], list[Student], dict[str, int]]:
    try:
        worksheet = spreadsheet.worksheet("Students")
    except gspread.WorksheetNotFound as error:
        raise ValueError("The Sheet has no Students tab; run python main.py --init.") from error
    rows = worksheet.get_all_values()
    if not rows:
        raise ValueError("Students tab must have a header row.")
    indexes = {value.strip().casefold(): i for i, value in enumerate(rows[0])}
    missing = [header for header in STUDENTS_HEADERS if header.casefold() not in indexes]
    if missing:
        raise ValueError(f"Students tab is missing columns: {', '.join(missing)}")

    students: list[Student] = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = {
            header.casefold(): row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(row)
            else ""
            for header in STUDENTS_HEADERS
        }
        if values["status"].casefold() in {"", "pending"} and values["student name"] and values["email"]:
            students.append(Student(row_number, values))
    return worksheet, rows, students, indexes


def _write_student_row(
    worksheet: gspread.Worksheet,
    row_number: int,
    original_rows: list[list[str]],
    indexes: dict[str, int],
    updates: dict[str, str],
) -> None:
    row = list(original_rows[row_number - 1])
    required_length = max(indexes.values()) + 1
    row.extend([""] * (required_length - len(row)))
    for column, value in updates.items():
        row[indexes[column.casefold()]] = value
    worksheet.update([row], f"A{row_number}", value_input_option="RAW")
    original_rows[row_number - 1] = row


def _drive_file_list(drive: Any, folder_id: str) -> Iterator[dict[str, Any]]:
    folder = drive.files().get(
        fileId=folder_id,
        fields="driveId",
        supportsAllDrives=True,
    ).execute()
    query_options: dict[str, Any] = {}
    if folder.get("driveId"):
        query_options.update(corpora="drive", driveId=folder["driveId"])
    page_token = None
    while True:
        result = drive.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            pageSize=1000,
            pageToken=page_token,
            fields="nextPageToken, files(id, name, mimeType)",
            includeItemsFromAllDrives=True,
            supportsAllDrives=True,
            **query_options,
        ).execute()
        yield from result.get("files", [])
        page_token = result.get("nextPageToken")
        if not page_token:
            break


def _download_drive_file(drive: Any, file_id: str, target: Path) -> None:
    request = drive.files().get_media(fileId=file_id, supportsAllDrives=True)
    with target.open("wb") as file_handle:
        downloader = MediaIoBaseDownload(file_handle, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()


@contextmanager
def collect_existing_certificates(
    settings: dict[str, str],
    drive: Any,
) -> Generator[list[CertificateFile], None, None]:
    if settings["SOURCE_LOCATION"] == "LOCAL":
        folder_value = _env_value("LOCAL_EXISTING_CERTS_FOLDER")
        if not folder_value:
            raise ValueError("Set LOCAL_EXISTING_CERTS_FOLDER for LOCAL mode.")
        folder = Path(folder_value).expanduser()
        if not folder.is_dir():
            raise FileNotFoundError(f"Certificate folder does not exist: {folder}")
        yield [
            CertificateFile(path, path.name)
            for path in sorted(folder.rglob("*"))
            if path.is_file() and path.suffix.lower() in SUPPORTED_CERTIFICATES
        ]
        return

    folder_id = _env_value("DRIVE_EXISTING_CERTS_FOLDER_ID")
    if not folder_id:
        raise ValueError("Set DRIVE_EXISTING_CERTS_FOLDER_ID for DRIVE mode.")
    with tempfile.TemporaryDirectory(prefix="certificate_sender_") as temporary_folder:
        certificates = []
        for index, item in enumerate(_drive_file_list(drive, folder_id)):
            name = item.get("name", f"certificate_{index}")
            if Path(name).suffix.lower() not in SUPPORTED_CERTIFICATES:
                continue
            target = Path(temporary_folder) / f"{index}_{_clean_filename(name)}"
            _download_drive_file(drive, item["id"], target)
            certificates.append(CertificateFile(target, name, item["id"]))
        yield certificates


def extract_text(certificate: CertificateFile) -> str:
    if certificate.path.suffix.lower() == ".pdf":
        with certificate.path.open("rb") as source:
            text = "\n".join(page.extract_text() or "" for page in PdfReader(source).pages)
        if len(text.strip()) >= 10:
            return text
        pages = convert_from_path(str(certificate.path), dpi=200)
        return "\n".join(pytesseract.image_to_string(page) for page in pages)

    from PIL import Image, ImageSequence

    with Image.open(certificate.path) as image:
        return "\n".join(pytesseract.image_to_string(frame) for frame in ImageSequence.Iterator(image))


def match_student(text: str, students: Sequence[Student]) -> tuple[Student | None, int]:
    normalized_text = " ".join(text.casefold().split())
    if not normalized_text:
        return None, 0
    scored = sorted(
        (
            (fuzz.partial_ratio(" ".join(student.name.casefold().split()), normalized_text), student)
            for student in students
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    if not scored or scored[0][0] < MATCH_THRESHOLD:
        return None, scored[0][0] if scored else 0
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None, scored[0][0]
    return scored[0][1], scored[0][0]


def _clean_filename(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .") or "Certificate"


def _preview(text: str) -> str:
    return " ".join(text.split())[:500]


def _record_unmatched(spreadsheet: gspread.Spreadsheet, filename: str, text: str) -> None:
    sheet = spreadsheet.worksheet("Unmatched_Files")
    sheet.append_row(
        [filename, _preview(text), datetime.now(timezone.utc).isoformat(timespec="seconds")],
        value_input_option="RAW",
    )


def _replace_paragraph_text(paragraph: Any, replacements: dict[str, str]) -> None:
    original = paragraph.text
    updated = original
    for placeholder, value in replacements.items():
        updated = updated.replace(placeholder, value)
    if updated != original:
        if paragraph.runs:
            paragraph.runs[0].text = updated
            for run in paragraph.runs[1:]:
                run.text = ""
        else:
            paragraph.add_run(updated)


def _replacements(student: Student) -> dict[str, str]:
    return {
        "{{Student Name}}": student.name,
        "{{Course}}": student.course,
    }


def _replace_docx_placeholders(path: Path, student: Student) -> None:
    if Document is None:
        raise RuntimeError("python-docx is required to edit DOCX templates.")
    document = Document(str(path))
    replacements = _replacements(student)
    for paragraph in document.paragraphs:
        _replace_paragraph_text(paragraph, replacements)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    _replace_paragraph_text(paragraph, replacements)
    for section in document.sections:
        for part in (section.header, section.footer):
            for paragraph in part.paragraphs:
                _replace_paragraph_text(paragraph, replacements)
    document.save(str(path))


def _replace_pptx_placeholders(path: Path, student: Student) -> None:
    if Presentation is None:
        raise RuntimeError("python-pptx is required to edit PPTX templates.")
    presentation = Presentation(str(path))
    replacements = _replacements(student)

    def visit_shapes(shapes: Any) -> None:
        for shape in shapes:
            if getattr(shape, "has_text_frame", False):
                for paragraph in shape.text_frame.paragraphs:
                    _replace_paragraph_text(paragraph, replacements)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    for cell in row.cells:
                        for paragraph in cell.text_frame.paragraphs:
                            _replace_paragraph_text(paragraph, replacements)
            if getattr(shape, "shape_type", None) == 6:
                visit_shapes(shape.shapes)

    for slide in presentation.slides:
        visit_shapes(slide.shapes)
    presentation.save(str(path))


def _find_libreoffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def _convert_office_to_pdf(source: Path, target: Path) -> None:
    office = _find_libreoffice()
    if office:
        subprocess.run(
            [office, "--headless", "--convert-to", "pdf", "--outdir", str(target.parent), str(source)],
            check=True,
            capture_output=True,
            text=True,
        )
        converted = target.parent / f"{source.stem}.pdf"
        if converted != target:
            converted.replace(target)
        if target.is_file():
            return

    if source.suffix.lower() == ".docx":
        try:
            convert_docx_to_pdf(str(source), str(target))
        except Exception as error:
            raise RuntimeError(
                "DOCX-to-PDF conversion failed. Install LibreOffice or Microsoft Word for docx2pdf."
            ) from error
        if target.is_file():
            return

    raise RuntimeError(
        "Office-to-PDF conversion requires LibreOffice (recommended). "
        "For DOCX only, docx2pdf also requires Microsoft Word on Windows/macOS."
    )


def _export_google_slides(student: Student, slides: Any, drive: Any, output: Path) -> None:
    template_id = _env_value("DRIVE_TEMPLATE_SLIDES_ID")
    if not template_id:
        raise ValueError("Set DRIVE_TEMPLATE_SLIDES_ID to use a Google Slides template.")
    copy = drive.files().copy(
        fileId=template_id,
        body={"name": f"{student.name} - {student.course} Certificate"},
        supportsAllDrives=True,
    ).execute()
    copy_id = copy["id"]
    try:
        requests = [
            {
                "replaceAllText": {
                    "containsText": {"text": placeholder, "matchCase": True},
                    "replaceText": value,
                }
            }
            for placeholder, value in _replacements(student).items()
        ]
        slides.presentations().batchUpdate(
            presentationId=copy_id,
            body={"requests": requests},
        ).execute()
        pdf_bytes = drive.files().export(fileId=copy_id, mimeType="application/pdf").execute()
        output.write_bytes(pdf_bytes)
    finally:
        drive.files().delete(fileId=copy_id).execute()


def _archive_pdf(drive: Any, pdf_path: Path) -> str:
    folder_id = _env_value("DRIVE_ARCHIVE_FOLDER_ID")
    if not folder_id:
        return ""
    with pdf_path.open("rb") as pdf_file:
        media = MediaIoBaseUpload(pdf_file, mimetype="application/pdf", resumable=False)
        uploaded = drive.files().create(
            body={"name": pdf_path.name, "parents": [folder_id]},
            media_body=media,
            fields="id",
            supportsAllDrives=True,
        ).execute()
    return uploaded["id"]


def _stage_metadata(location: str, reference: str, filename: str) -> str:
    return json.dumps(
        {"kind": location, "reference": reference, "filename": filename},
        ensure_ascii=False,
    )


def stage_matching(
    services: Services,
    settings: dict[str, str],
    worksheet: gspread.Worksheet,
    rows: list[list[str]],
    students: list[Student],
    indexes: dict[str, int],
) -> None:
    if not students:
        print("No blank or Pending student rows to stage.")
        return
    remaining = list(students)
    staged_status = "Pending Approval" if settings["HUMAN_IN_THE_LOOP"] == "TRUE" else "Ready to Send"
    with collect_existing_certificates(settings, services.drive) as certificates:
        print(f"Found {len(certificates)} existing certificate file(s).")
        for certificate in certificates:
            try:
                text = extract_text(certificate)
            except Exception as error:
                text = f"Extraction failed: {type(error).__name__}: {error}"
                _record_unmatched(services.spreadsheet, certificate.display_name, text)
                print(f"Could not read {certificate.display_name}: {error}")
                continue
            student, score = match_student(text, remaining)
            if student is None:
                _record_unmatched(services.spreadsheet, certificate.display_name, text)
                print(f"Unmatched: {certificate.display_name} (score {score})")
                continue
            if certificate.drive_file_id:
                notes = _stage_metadata("drive", certificate.drive_file_id, certificate.display_name)
            else:
                notes = _stage_metadata("local", str(certificate.path.resolve()), certificate.display_name)
            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write_student_row(
                worksheet,
                student.row_number,
                rows,
                indexes,
                {
                    "Status": staged_status,
                    "Matched File": certificate.display_name,
                    "Match Score": str(score),
                    "Timestamp": timestamp,
                    "Notes": notes,
                },
            )
            remaining.remove(student)
            print(f"Staged {certificate.display_name} for {student.name} ({score}%). Status: {staged_status}.")


def stage_generated(
    services: Services,
    settings: dict[str, str],
    worksheet: gspread.Worksheet,
    rows: list[list[str]],
    students: list[Student],
    indexes: dict[str, int],
) -> None:
    if not students:
        print("No blank or Pending student rows to stage.")
        return
    location = settings["SOURCE_LOCATION"]
    template_value = (
        _env_value("LOCAL_TEMPLATE_PATH")
        if location == "LOCAL"
        else _env_value("DRIVE_TEMPLATE_SLIDES_ID")
    )
    if not template_value:
        raise ValueError(
            "Set LOCAL_TEMPLATE_PATH for LOCAL generation or DRIVE_TEMPLATE_SLIDES_ID for DRIVE generation."
        )
    template_path = Path(template_value).expanduser() if location == "LOCAL" else None
    if template_path is not None and not template_path.is_file():
        raise FileNotFoundError(f"Template file does not exist: {template_path}")
    if template_path is not None and template_path.suffix.lower() not in {".pptx", ".docx"}:
        raise ValueError("LOCAL_TEMPLATE_PATH must be a .pptx or .docx file.")

    STAGING_FOLDER.mkdir(exist_ok=True)
    staged_status = "Pending Approval" if settings["HUMAN_IN_THE_LOOP"] == "TRUE" else "Ready to Send"
    for student in students:
        output_name = f"{student.row_number}_{_clean_filename(student.name)}_Certificate.pdf"
        output = STAGING_FOLDER / output_name
        if template_path is None:
            _export_google_slides(student, services.slides, services.drive, output)
            drive_file_id = _archive_pdf(services.drive, output)
            notes = _stage_metadata(
                "drive" if drive_file_id else "local",
                drive_file_id or str(output.resolve()),
                output.name,
            )
        else:
            working_copy = STAGING_FOLDER / (
                f"{student.row_number}_{_clean_filename(student.name)}{template_path.suffix.lower()}"
            )
            shutil.copy2(template_path, working_copy)
            if template_path.suffix.lower() == ".docx":
                _replace_docx_placeholders(working_copy, student)
            else:
                _replace_pptx_placeholders(working_copy, student)
            _convert_office_to_pdf(working_copy, output)
            working_copy.unlink(missing_ok=True)
            drive_file_id = _archive_pdf(services.drive, output)
            notes = _stage_metadata(
                "drive" if drive_file_id else "local",
                drive_file_id or str(output.resolve()),
                output.name,
            )

        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _write_student_row(
            worksheet,
            student.row_number,
            rows,
            indexes,
            {
                "Status": staged_status,
                "Matched File": output.name,
                "Match Score": "",
                "Timestamp": timestamp,
                "Notes": notes,
            },
        )
        print(f"Generated and staged {output.name} for {student.name}. Status: {staged_status}.")


def stage(services: Services) -> None:
    settings = load_settings(services.spreadsheet)
    worksheet, rows, students, indexes = load_students(services.spreadsheet)
    if settings["WORKFLOW_MODE"] == "MATCH_EXISTING":
        stage_matching(services, settings, worksheet, rows, students, indexes)
    else:
        stage_generated(services, settings, worksheet, rows, students, indexes)


def _certificate_bytes(drive: Any, notes: dict[str, str]) -> tuple[bytes, str]:
    if notes.get("kind") == "drive":
        buffer = BytesIO()
        request = drive.files().get_media(fileId=notes["reference"], supportsAllDrives=True)
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        filename = notes.get("filename", "Certificate.pdf")
        data = buffer.getvalue()
    else:
        path = Path(notes["reference"])
        if not path.is_file():
            raise FileNotFoundError(f"Staged certificate no longer exists: {path}")
        filename = notes.get("filename", path.name)
        data = path.read_bytes()

    if Path(filename).suffix.lower() == ".pdf":
        return data, filename
    from PIL import Image, ImageSequence

    with Image.open(BytesIO(data)) as image:
        frames = [frame.convert("RGB") for frame in ImageSequence.Iterator(image)]
        pdf = BytesIO()
        frames[0].save(pdf, format="PDF", save_all=True, append_images=frames[1:])
    return pdf.getvalue(), f"{Path(filename).stem}.pdf"


def _render_email_template(template: str, student: Student) -> str:
    return template.replace("{{Student Name}}", student.name).replace("{{Course}}", student.course)


def _parse_cc_recipients(value: str) -> list[str]:
    recipients = []
    for _, address in getaddresses([value]):
        address = address.strip()
        if not address:
            continue
        if "@" not in address or any(character.isspace() for character in address):
            raise ValueError(f"Invalid address in Settings.EMAIL_CC: {address!r}")
        if address.casefold() not in {recipient.casefold() for recipient in recipients}:
            recipients.append(address)
    return recipients


def _load_email_logo() -> tuple[bytes, str] | None:
    logo_path_value = _env_value("EMAIL_LOGO_PATH")
    if not logo_path_value:
        return None

    logo_path = Path(logo_path_value).expanduser()
    if not logo_path.is_file():
        raise FileNotFoundError(f"Email logo file does not exist: {logo_path}")
    mime_type, _ = mimetypes.guess_type(logo_path.name)
    supported_types = {"image/png", "image/jpeg", "image/gif"}
    if mime_type not in supported_types:
        raise ValueError("EMAIL_LOGO_PATH must point to a PNG, JPEG, or GIF image.")
    return logo_path.read_bytes(), mime_type.split("/", maxsplit=1)[1]


def _build_email_message(
    sender: str,
    student: Student,
    subject_template: str,
    body_template: str,
    attachment: bytes,
    *,
    signature_name: str = "",
    signature_title: str = "",
    cc_recipients: Sequence[str] = (),
    logo: tuple[bytes, str] | None = None,
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = _render_email_template(subject_template, student)
    sender_name = _env_value("GMAIL_SENDER_NAME") or DEFAULT_GMAIL_SENDER_NAME
    message["From"] = formataddr((sender_name, sender))
    message["To"] = student.email
    if cc_recipients:
        message["Cc"] = ", ".join(cc_recipients)

    logo_content_id = make_msgid() if logo else ""
    body = _render_email_template(body_template, student).rstrip()
    signature_lines = [line for line in (signature_name, signature_title) if line]
    plain_body = body
    if signature_lines:
        plain_body += "\n" + "\n".join(signature_lines)
    message.set_content(plain_body)
    html_body = html.escape(body).replace("\n", "<br>\n")
    if signature_lines:
        html_body += (
            '<div style="font-family:Arial,sans-serif;font-size:14px;'
            'line-height:1.2;margin:0;padding:0;">'
        )
        if signature_name:
            html_body += (
                '<strong style="color:#e85b22;">'
                f"{html.escape(signature_name)}</strong>"
            )
        if signature_title:
            if signature_name:
                html_body += "<br>"
            html_body += f"<strong>{html.escape(signature_title)}</strong>"
        html_body += "</div>"
    if logo:
        html_body += (
            '<div style="margin-top:12px;">'
            f'<img src="cid:{logo_content_id[1:-1]}" alt="Logo" width="140" '
            'style="width:140px;max-width:100%;height:auto;"></div>'
        )
    message.add_alternative(html_body, subtype="html")
    if logo:
        html_part = message.get_body(preferencelist=("html",))
        if html_part is None:
            raise RuntimeError("Could not construct the HTML email body for the inline logo.")
        html_part.add_related(
            logo[0],
            maintype="image",
            subtype=logo[1],
            cid=logo_content_id,
            disposition="inline",
        )

    message.add_attachment(
        attachment,
        maintype="application",
        subtype="pdf",
        filename=f"{_clean_filename(student.name)}_Certificate.pdf",
    )
    return message


def _encode_email_message(message: EmailMessage) -> str:
    raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    return raw_message


def _send_email(gmail_service: Any, message: EmailMessage) -> None:
    gmail_service.users().messages().send(
        userId="me",
        body={"raw": _encode_email_message(message)},
    ).execute()


def _create_gmail_draft(gmail_service: Any, message: EmailMessage) -> str:
    draft = gmail_service.users().drafts().create(
        userId="me",
        body={"message": {"raw": _encode_email_message(message)}},
    ).execute()
    return draft["id"]


def _update_gmail_draft(
    gmail_service: Any,
    draft_id: str,
    message: EmailMessage,
) -> tuple[str, bool]:
    try:
        draft = gmail_service.users().drafts().update(
            userId="me",
            id=draft_id,
            body={"message": {"raw": _encode_email_message(message)}},
        ).execute()
    except HttpError as error:
        if error.resp.status == 400 and "Message not a draft" in str(error):
            return _create_gmail_draft(gmail_service, message), True
        raise
    return draft["id"], False


def send_staged(services: Services) -> None:
    settings = load_settings(services.spreadsheet)
    worksheet, _, _, indexes = load_students(services.spreadsheet)
    all_rows = worksheet.get_all_values()
    hitl = settings["HUMAN_IN_THE_LOOP"] == "TRUE"
    candidates: list[tuple[int, dict[str, str]]] = []
    for row_number, row in enumerate(all_rows[1:], start=2):
        values = {
            header.casefold(): row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(row)
            else ""
            for header in STUDENTS_HEADERS
        }
        status = values["status"]
        allowed_status = status == "Approved" if hitl else status in {"Approved", "Ready to Send"}
        if allowed_status and values["email"] and values["student name"] and values["notes"]:
            candidates.append((row_number, values))

    if not candidates:
        print("No eligible staged certificates found.")
        if hitl:
            print('Set the row Status to exactly "Approved" after reviewing the certificate.')
        else:
            print('Stage rows must have Status "Ready to Send" or "Approved".')
        return

    print("Certificates queued:")
    for row_number, values in candidates:
        print(f"  Row {row_number}: {values['student name']} <{values['email']}> [{values['status']}]")
    sender = _env_value("GMAIL_SENDER")
    if not sender:
        raise ValueError("Set GMAIL_SENDER before running --send.")
    sender_name = _env_value("GMAIL_SENDER_NAME") or DEFAULT_GMAIL_SENDER_NAME
    print(
        f"During each send, Gmail's Send mail as name for {sender} will temporarily change "
        f"to {sender_name!r}, then be restored. Other mail sent at that same time may use "
        "the temporary name."
    )
    try:
        confirmation = input('Type SEND to confirm and continue: ').strip()
    except EOFError:
        print("No confirmation received; nothing was sent.")
        return
    if confirmation != "SEND":
        print("Confirmation not provided; nothing was sent.")
        return

    cc_recipients = _parse_cc_recipients(settings.get("EMAIL_CC", ""))
    logo = _load_email_logo()
    gmail_service = _authenticate_gmail_for_send()

    subject_template = settings["EMAIL_SUBJECT"]
    body_template = settings["EMAIL_BODY"]
    for row_number, values in candidates:
        all_rows = worksheet.get_all_values()
        if row_number > len(all_rows):
            print(f"Skipping deleted student row {row_number}.")
            continue
        current_row = all_rows[row_number - 1]
        current_values = {
            header.casefold(): current_row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(current_row)
            else ""
            for header in STUDENTS_HEADERS
        }
        status = current_values["status"]
        still_eligible = status == "Approved" if hitl else status in {"Approved", "Ready to Send"}
        if (
            not still_eligible
            or current_values["student name"] != values["student name"]
            or current_values["email"] != values["email"]
            or current_values["notes"] != values["notes"]
        ):
            print(f"Skipping row {row_number}: approval or staged details changed after confirmation.")
            continue

        student = Student(row_number, values)
        note_data: dict[str, str] = {}
        email_sent = False
        try:
            note_data = json.loads(values["notes"])
            draft_id = note_data.get("gmail_draft_id")
            if draft_id:
                with _temporary_gmail_sender_name(gmail_service, sender, sender_name):
                    gmail_service.users().drafts().send(
                        userId="me",
                        body={"id": draft_id},
                    ).execute()
                    email_sent = True
            else:
                attachment, _ = _certificate_bytes(services.drive, note_data)
                message = _build_email_message(
                    sender,
                    student,
                    subject_template,
                    body_template,
                    attachment,
                    signature_name=settings["EMAIL_SIGNATURE_NAME"],
                    signature_title=settings["EMAIL_SIGNATURE_TITLE"],
                    cc_recipients=cc_recipients,
                    logo=logo,
                )
                with _temporary_gmail_sender_name(gmail_service, sender, sender_name):
                    _send_email(gmail_service, message)
                    email_sent = True
        except Exception as error:
            if email_sent:
                note_data["sender_name_restore_error"] = f"{type(error).__name__}: {error}"
                _write_student_row(
                    worksheet,
                    row_number,
                    all_rows,
                    indexes,
                    {
                        "Status": "Sent",
                        "Timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "Notes": json.dumps(note_data, ensure_ascii=False),
                    },
                )
                print(
                    f"Sent certificate to {student.email}, but failed to restore Gmail's "
                    f"previous sender name: {type(error).__name__}: {error}. "
                    "Check Gmail's Send mail as setting."
                )
                continue
            note_data["last_error"] = f"{type(error).__name__}: {error}"
            if not note_data.get("kind") or not note_data.get("reference"):
                note_data["previous_notes"] = values["notes"]
            _write_student_row(
                worksheet,
                row_number,
                all_rows,
                indexes,
                {
                    "Status": "Error",
                    "Timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "Notes": json.dumps(note_data, ensure_ascii=False),
                },
            )
            print(f"Failed for {student.email}: {type(error).__name__}: {error}")
            continue

        _write_student_row(
            worksheet,
            row_number,
            all_rows,
            indexes,
            {
                "Status": "Sent",
                "Timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )
        print(f"Sent certificate to {student.email}.")


def create_staged_drafts(services: Services) -> None:
    settings = load_settings(services.spreadsheet)
    worksheet, _, _, indexes = load_students(services.spreadsheet)
    rows = worksheet.get_all_values()
    candidates: list[tuple[int, dict[str, str]]] = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = {
            header.casefold(): row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(row)
            else ""
            for header in STUDENTS_HEADERS
        }
        if (
            values["status"] == "Approved"
            and values["email"]
            and values["student name"]
            and values["notes"]
        ):
            candidates.append((row_number, values))

    if not candidates:
        print('No approved staged rows found. Set a row Status to exactly "Approved" to create a draft.')
        return

    print("Approved certificates to draft:")
    for row_number, values in candidates:
        print(f"  Row {row_number}: {values['student name']} <{values['email']}> [{values['status']}]")
    try:
        confirmation = input('Type DRAFT to create Gmail drafts (no emails will be sent): ').strip()
    except EOFError:
        print("No confirmation received; no drafts were created.")
        return
    if confirmation != "DRAFT":
        print("Confirmation not provided; no drafts were created.")
        return

    sender = _env_value("GMAIL_SENDER")
    if not sender:
        raise ValueError("Set GMAIL_SENDER before running --draft.")
    cc_recipients = _parse_cc_recipients(settings.get("EMAIL_CC", ""))
    logo = _load_email_logo()
    gmail_service = authenticate_gmail()

    for row_number, values in candidates:
        current_rows = worksheet.get_all_values()
        if row_number > len(current_rows):
            print(f"Skipping deleted student row {row_number}.")
            continue
        current_row = current_rows[row_number - 1]
        current_values = {
            header.casefold(): current_row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(current_row)
            else ""
            for header in STUDENTS_HEADERS
        }
        if (
            current_values["status"] != "Approved"
            or current_values["student name"] != values["student name"]
            or current_values["email"] != values["email"]
            or current_values["notes"] != values["notes"]
        ):
            print(f"Skipping row {row_number}: staged details changed after confirmation.")
            continue

        try:
            note_data = json.loads(values["notes"])
            attachment, _ = _certificate_bytes(services.drive, note_data)
            student = Student(row_number, values)
            message = _build_email_message(
                sender,
                student,
                settings["EMAIL_SUBJECT"],
                settings["EMAIL_BODY"],
                attachment,
                signature_name=settings["EMAIL_SIGNATURE_NAME"],
                signature_title=settings["EMAIL_SIGNATURE_TITLE"],
                cc_recipients=cc_recipients,
                logo=logo,
            )
            draft_id = note_data.get("gmail_draft_id")
            if draft_id:
                note_data["gmail_draft_id"], recreated = _update_gmail_draft(
                    gmail_service,
                    draft_id,
                    message,
                )
                action = "Recreated" if recreated else "Updated"
            else:
                note_data["gmail_draft_id"] = _create_gmail_draft(gmail_service, message)
                action = "Created"
            _write_student_row(
                worksheet,
                row_number,
                current_rows,
                indexes,
                {
                    "Notes": json.dumps(note_data, ensure_ascii=False),
                    "Timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                },
            )
        except Exception as error:
            print(f"Draft creation failed for {values['email']}: {type(error).__name__}: {error}")
            continue
        print(f"{action} Gmail draft for {values['student name']}; no email was sent.")


def main() -> None:
    args = parse_args()
    _load_env()
    client, drive, slides = authenticate()
    sheet_id = _env_value("GOOGLE_SHEET_ID")

    if args.init or not sheet_id:
        spreadsheet = initialize_sheet(client)
        if args.init or not (args.stage or args.draft or args.send):
            return
        services = Services(spreadsheet, drive, slides)
    else:
        services = get_services(client, drive, slides)

    if args.stage:
        stage(services)
    elif args.draft:
        create_staged_drafts(services)
    elif args.send:
        send_staged(services)
    elif not args.init:
        raise SystemExit("Choose one action: --init, --stage, --draft, or --send.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1) from error
