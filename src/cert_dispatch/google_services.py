"""Google authentication, Sheets operations, and Drive file access."""
from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, Iterator, Sequence

import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

from .config import env_value
from .models import (
    CREDENTIAL_HEADERS,
    DEFAULT_SETTINGS,
    GMAIL_SCOPES,
    GOOGLE_SCOPES,
    SENT_LOG_SHEET,
    SUPPORTED_CERTIFICATES,
    STUDENT_ARCHIVE_HEADERS,
    STUDENTS_HEADERS,
    UNMATCHED_HEADERS,
    CertificateFile,
    Services,
    Student,
)
from .student_archive import archive_student_row, archive_student_rows, sync_student_rows
from .utils import clean_filename, preview


def authenticate() -> tuple[gspread.Client, Any]:
    key_path = Path(env_value("SERVICE_ACCOUNT_JSON")).expanduser()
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
    )


def authenticate_gmail(
    scopes: Sequence[str] = GMAIL_SCOPES,
) -> Any:
    oauth_credentials_path = Path(
        env_value("OAUTH_CREDENTIALS_JSON") or "oauth-credentials.json"
    ).expanduser()
    token_path = Path(env_value("OAUTH_TOKEN_JSON") or "token.json").expanduser()
    credentials = None
    granted_scopes: set[str] = set()
    if token_path.is_file():
        token_data = json.loads(token_path.read_text(encoding="utf-8"))
        if "granted_scopes" in token_data:
            saved_scopes = _scope_set(token_data["granted_scopes"])
        else:
            saved_scopes = _scope_set(token_data.get("scopes", []))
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


def _scope_set(scopes: Any) -> set[str]:
    if isinstance(scopes, str):
        return set(scopes.split())
    return set(scopes or ())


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
    if not missing:
        return

    managed_headers = (*CREDENTIAL_HEADERS, *STUDENT_ARCHIVE_HEADERS)
    managed_names = {header.casefold() for header in managed_headers}
    managed_missing = [header for header in missing if header.casefold() in managed_names]
    other_missing = [header for header in missing if header.casefold() not in managed_names]
    if other_missing:
        existing_headers.extend(other_missing)
        _set_sheet_values(worksheet, [existing_headers])

    if managed_missing:
        notes_index = next(
            (
                index
                for index, header in enumerate(existing_headers)
                if header.strip().casefold() == "notes"
            ),
            None,
        )
        if notes_index is None:
            existing_headers.extend(managed_missing)
        else:
            existing_managed_indexes = [
                index
                for index, header in enumerate(existing_headers)
                if header.strip().casefold() in managed_names
            ]
            insert_index = max([notes_index, *existing_managed_indexes]) + 1
            worksheet.insert_cols(
                [[""] for _ in managed_missing],
                col=insert_index + 1,
                inherit_from_before=insert_index + 1 > worksheet.col_count,
            )
            existing_headers[insert_index:insert_index] = managed_missing
        _set_sheet_values(worksheet, [existing_headers])


def _sent_log_sheet(spreadsheet: gspread.Spreadsheet) -> gspread.Worksheet:
    worksheet = _get_or_add_worksheet(
        spreadsheet,
        SENT_LOG_SHEET,
        rows=1000,
        cols=len(STUDENTS_HEADERS),
    )
    _initialize_header(worksheet, STUDENTS_HEADERS)
    return worksheet


def load_sent_log_rows(spreadsheet: gspread.Spreadsheet) -> list[list[str]]:
    return _sent_log_sheet(spreadsheet).get_all_values()


def append_sent_log_row(
    spreadsheet: gspread.Spreadsheet,
    source_headers: Sequence[str],
    source_row: Sequence[str],
) -> None:
    worksheet = _sent_log_sheet(spreadsheet)
    rows = worksheet.get_all_values()
    source_indexes = {
        header.strip().casefold(): index
        for index, header in enumerate(source_headers)
    }
    log_indexes = {
        header.strip().casefold(): index
        for index, header in enumerate(rows[0])
    }
    if "record id" not in source_indexes or "record id" not in log_indexes:
        raise ValueError("Students and Sent Log tabs must have a Record ID column.")
    if "status" not in source_indexes or "status" not in log_indexes:
        raise ValueError("Students and Sent Log tabs must have a Status column.")
    record_id = (
        source_row[source_indexes["record id"]]
        if source_indexes["record id"] < len(source_row)
        else ""
    ).strip()
    status = (
        source_row[source_indexes["status"]]
        if source_indexes["status"] < len(source_row)
        else ""
    ).strip()
    if not record_id:
        raise ValueError("Cannot log a sent certificate without a Record ID.")
    if status not in {"Sent", "Revoked"}:
        raise ValueError(f"Cannot add a certificate with Status {status!r} to Sent Log.")
    existing_ids = {
        row[log_indexes["record id"]].strip().casefold()
        for row in rows[1:]
        if log_indexes["record id"] < len(row)
    }
    if record_id.casefold() in existing_ids:
        return

    log_row = [
        source_row[source_indexes[header.strip().casefold()]]
        if header.strip().casefold() in source_indexes
        and source_indexes[header.strip().casefold()] < len(source_row)
        else ""
        for header in rows[0]
    ]
    worksheet.append_row(log_row, value_input_option="RAW")


def update_sent_log_status(
    spreadsheet: gspread.Spreadsheet,
    record_id: str,
    status: str,
) -> None:
    if status != "Revoked":
        raise ValueError("Sent Log status may only be changed to Revoked.")
    worksheet = _sent_log_sheet(spreadsheet)
    rows = worksheet.get_all_values()
    indexes = {
        header.strip().casefold(): index
        for index, header in enumerate(rows[0])
    }
    if "record id" not in indexes or "status" not in indexes:
        raise ValueError("Sent Log tab must have Record ID and Status columns.")
    for row_number, row in enumerate(rows[1:], start=2):
        if indexes["record id"] < len(row) and row[indexes["record id"]].strip() == record_id:
            worksheet.update_cell(row_number, indexes["status"] + 1, status)
            return
    raise ValueError(f"Sent Log has no certificate with Record ID {record_id!r}.")


def initialize_sheet(client: gspread.Client) -> gspread.Spreadsheet:
    sheet_id = env_value("GOOGLE_SHEET_ID")
    if not sheet_id:
        raise ValueError(
            "Create a blank Google Sheet in your own Drive, share it with the service-account "
            "email as Editor, and set its ID as GOOGLE_SHEET_ID in .env. Then run "
            "`cert-dispatch init`. "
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
    _sent_log_sheet(spreadsheet)

    settings_sheet = _get_or_add_worksheet(spreadsheet, "Settings", rows=20, cols=2)
    settings_values = settings_sheet.get_all_values()
    if not settings_values or not any(value.strip() for value in settings_values[0]):
        _set_sheet_values(
            settings_sheet,
            [["Setting", "Value"], *[list(row) for row in DEFAULT_SETTINGS]],
        )
    else:
        settings_header = {
            value.strip().casefold(): index
            for index, value in enumerate(settings_values[0])
        }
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

    print(
        "Initialized control center: "
        f"https://docs.google.com/spreadsheets/d/{spreadsheet.id}/edit"
    )
    return spreadsheet


def get_services(client: gspread.Client, drive: Any) -> Services:
    sheet_id = env_value("GOOGLE_SHEET_ID")
    if not sheet_id:
        raise ValueError("GOOGLE_SHEET_ID is empty; initialize the control center first.")
    spreadsheet = client.open_by_key(sheet_id)
    return Services(spreadsheet=spreadsheet, drive=drive)


def load_settings(spreadsheet: gspread.Spreadsheet) -> dict[str, str]:
    try:
        rows = spreadsheet.worksheet("Settings").get_all_values()
    except gspread.WorksheetNotFound as error:
        raise ValueError(
            "The Sheet has no Settings tab; run `cert-dispatch init`."
        ) from error
    settings = {key.strip().upper(): value.strip() for key, value, *_ in rows[1:] if key.strip()}
    for key, default in DEFAULT_SETTINGS:
        settings.setdefault(key, default)

    settings["WORKFLOW_MODE"] = settings["WORKFLOW_MODE"].upper()
    settings["SOURCE_LOCATION"] = settings["SOURCE_LOCATION"].upper()
    settings["HUMAN_IN_THE_LOOP"] = settings["HUMAN_IN_THE_LOOP"].upper()
    settings["QR_COLOR"] = settings["QR_COLOR"].upper()
    if settings["WORKFLOW_MODE"] not in {"MATCH_EXISTING", "GENERATE_TEMPLATE"}:
        raise ValueError("Settings.WORKFLOW_MODE must be MATCH_EXISTING or GENERATE_TEMPLATE.")
    if settings["SOURCE_LOCATION"] not in {"DRIVE", "LOCAL"}:
        raise ValueError("Settings.SOURCE_LOCATION must be DRIVE or LOCAL.")
    if settings["HUMAN_IN_THE_LOOP"] not in {"TRUE", "FALSE"}:
        raise ValueError("Settings.HUMAN_IN_THE_LOOP must be TRUE or FALSE.")
    if settings["QR_COLOR"] not in {"WHITE", "BLACK"}:
        raise ValueError("Settings.QR_COLOR must be WHITE or BLACK.")
    return settings


def load_students(
    spreadsheet: gspread.Spreadsheet,
) -> tuple[gspread.Worksheet, list[list[str]], list[Student], dict[str, int]]:
    try:
        worksheet = spreadsheet.worksheet("Students")
    except gspread.WorksheetNotFound as error:
        raise ValueError(
            "The Sheet has no Students tab; run `cert-dispatch init`."
        ) from error
    rows = worksheet.get_all_values()
    if not rows:
        raise ValueError("Students tab must have a header row.")
    indexes = {value.strip().casefold(): i for i, value in enumerate(rows[0])}
    missing = [header for header in STUDENTS_HEADERS if header.casefold() not in indexes]
    if missing:
        raise ValueError(f"Students tab is missing columns: {', '.join(missing)}")

    sent_log_rows = load_sent_log_rows(spreadsheet)
    sent_log_indexes = {
        header.strip().casefold(): index
        for index, header in enumerate(sent_log_rows[0])
    }
    if "record id" not in sent_log_indexes:
        raise ValueError("Sent Log tab must have a Record ID column.")
    if "status" not in sent_log_indexes:
        raise ValueError("Sent Log tab must have a Status column.")
    logged_statuses: dict[str, str] = {}
    for row_number, row in enumerate(sent_log_rows[1:], start=2):
        if not any(value.strip() for value in row):
            continue
        record_id_index = sent_log_indexes["record id"]
        status_index = sent_log_indexes["status"]
        if record_id_index >= len(row) or not row[record_id_index].strip():
            raise ValueError(f"Sent Log row {row_number} is missing a Record ID.")
        if status_index >= len(row):
            raise ValueError(f"Sent Log row {row_number} is missing a Status.")
        record_id = row[record_id_index].strip()
        status = row[status_index].strip()
        if status not in {"Sent", "Revoked"}:
            raise ValueError("Sent Log Status must be exactly Sent or Revoked.")
        key = record_id.casefold()
        if key in logged_statuses:
            raise ValueError(f"Sent Log contains duplicate Record ID {record_id!r}.")
        logged_statuses[key] = status
    sent_log_ids = {
        row[sent_log_indexes["record id"]].strip()
        for row in sent_log_rows[1:]
        if sent_log_indexes["record id"] < len(row)
        and row[sent_log_indexes["record id"]].strip()
    }
    revoked_log_rows = [
        row
        for row in sent_log_rows[1:]
        if sent_log_indexes["status"] < len(row)
        and row[sent_log_indexes["status"]].strip() == "Revoked"
    ]
    if revoked_log_rows:
        archive_student_rows(sent_log_rows[0], revoked_log_rows)
    rows = _remove_logged_student_rows(worksheet, rows, indexes, sent_log_ids)
    rows = sync_student_rows(worksheet, rows, indexes, sent_log_ids)

    record_id_index = indexes["record id"]
    status_index = indexes["status"]
    notes_index = indexes["notes"]
    for row in rows[1:]:
        status = row[status_index].strip() if status_index < len(row) else ""
        record_id = row[record_id_index].strip() if record_id_index < len(row) else ""
        if status == "Revoked":
            append_sent_log_row(spreadsheet, rows[0], row)
            if logged_statuses.get(record_id.casefold()) != "Revoked":
                update_sent_log_status(spreadsheet, record_id, "Revoked")
            sent_log_ids.add(record_id)
        elif status == "Sent" and notes_index < len(row):
            try:
                note_data = json.loads(row[notes_index])
            except json.JSONDecodeError:
                note_data = {}
            if isinstance(note_data, dict) and note_data.get("sent_log_recorded") is True:
                append_sent_log_row(spreadsheet, rows[0], row)
                sent_log_ids.add(record_id)

    rows = _remove_logged_student_rows(worksheet, rows, indexes, sent_log_ids)
    students: list[Student] = []
    for row_number, row in enumerate(rows[1:], start=2):
        values = {
            header.casefold(): row[indexes[header.casefold()]].strip()
            if indexes[header.casefold()] < len(row)
            else ""
            for header in STUDENTS_HEADERS
        }
        if (
            values["status"].casefold() in {"", "pending"}
            and values["student name"]
            and values["email"]
        ):
            students.append(Student(row_number, values))
    return worksheet, rows, students, indexes


def _remove_logged_student_rows(
    worksheet: gspread.Worksheet,
    rows: list[list[str]],
    indexes: dict[str, int],
    sent_log_ids: set[str],
) -> list[list[str]]:
    record_id_index = indexes["record id"]
    sent_log_keys = {record_id.casefold() for record_id in sent_log_ids}
    row_numbers = [
        row_number
        for row_number, row in enumerate(rows[1:], start=2)
        if record_id_index < len(row)
        and row[record_id_index].strip().casefold() in sent_log_keys
    ]
    if not row_numbers:
        return rows
    for row_number in reversed(row_numbers):
        worksheet.delete_rows(row_number)
    deleted = set(row_numbers)
    return [
        rows[0],
        *(
            row
            for row_number, row in enumerate(rows[1:], start=2)
            if row_number not in deleted
        ),
    ]


def write_student_row(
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
    archive_student_row(original_rows[0], row)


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
        folder_value = env_value("LOCAL_EXISTING_CERTS_FOLDER")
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

    folder_id = env_value("DRIVE_EXISTING_CERTS_FOLDER_ID")
    if not folder_id:
        raise ValueError("Set DRIVE_EXISTING_CERTS_FOLDER_ID for DRIVE mode.")
    with tempfile.TemporaryDirectory(prefix="certificate_sender_") as temporary_folder:
        certificates = []
        for index, item in enumerate(_drive_file_list(drive, folder_id)):
            name = item.get("name", f"certificate_{index}")
            if Path(name).suffix.lower() not in SUPPORTED_CERTIFICATES:
                continue
            target = Path(temporary_folder) / f"{index}_{clean_filename(name)}"
            _download_drive_file(drive, item["id"], target)
            certificates.append(CertificateFile(target, name, item["id"]))
        yield certificates


def record_unmatched(spreadsheet: gspread.Spreadsheet, filename: str, text: str) -> None:
    sheet = spreadsheet.worksheet("Unmatched_Files")
    sheet.append_row(
        [filename, preview(text), datetime.now(timezone.utc).isoformat(timespec="seconds")],
        value_input_option="RAW",
    )


def archive_pdf(drive: Any, pdf_path: Path) -> str:
    folder_id = env_value("DRIVE_ARCHIVE_FOLDER_ID")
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
