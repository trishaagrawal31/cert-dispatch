"""Gmail message composition, draft management, and approved sending."""
from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid
from io import BytesIO
from pathlib import Path
from typing import Any, Sequence

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from .config import env_value
from .google_services import (
    authenticate_gmail,
    append_sent_log_row,
    load_settings,
    load_students,
    write_student_row,
)
from .models import (
    DEFAULT_GMAIL_SENDER_NAME,
    SENT_LOG_SHEET,
    STUDENTS_HEADERS,
    Services,
    Student,
)
from .utils import clean_filename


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


def _render_email_template(
    template: str,
    student: Student,
    *,
    first_name_salutation: bool = False,
) -> str:
    if first_name_salutation:
        name_parts = student.name.split(maxsplit=1)
        first_name = name_parts[0] if name_parts else "there"
        template = re.sub(
            r"^([ \t]*(?:hi|hello|dear)[ \t]+)\{\{Student Name\}\}",
            lambda match: f"{match.group(1)}{first_name}",
            template,
            count=1,
            flags=re.IGNORECASE,
        )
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
    logo_path_value = env_value("EMAIL_LOGO_PATH")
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
    sender_name = env_value("GMAIL_SENDER_NAME") or DEFAULT_GMAIL_SENDER_NAME
    message["From"] = formataddr((sender_name, sender))
    message["To"] = student.email
    if cc_recipients:
        message["Cc"] = ", ".join(cc_recipients)

    logo_content_id = (
        make_msgid(domain=sender.rsplit("@", maxsplit=1)[-1]) if logo else ""
    )
    body = _render_email_template(
        body_template,
        student,
        first_name_salutation=True,
    ).rstrip()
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
            filename=f"airc-logo.{logo[1]}",
            disposition="inline",
        )

    message.add_attachment(
        attachment,
        maintype="application",
        subtype="pdf",
        filename=f"{clean_filename(student.name)}_Certificate.pdf",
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
        if error.resp.status == 404 or (
            error.resp.status == 400 and "Message not a draft" in str(error)
        ):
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
        print(
            f"  Row {row_number}: {values['student name']} "
            f"<{values['email']}> [{values['status']}]"
        )
    sender = env_value("GMAIL_SENDER")
    if not sender:
        raise ValueError("Set GMAIL_SENDER before running the send command.")
    sender_name = env_value("GMAIL_SENDER_NAME") or DEFAULT_GMAIL_SENDER_NAME
    print(f"Sending from the configured AIRC alias: {sender_name} <{sender}>.")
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
    gmail_service = authenticate_gmail()

    subject_template = settings["EMAIL_SUBJECT"]
    body_template = settings["EMAIL_BODY"]
    for row_number, values in reversed(candidates):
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
            print(
                f"Skipping row {row_number}: approval or staged details "
                "changed after confirmation."
            )
            continue

        student = Student(row_number, values)
        note_data: dict[str, str] = {}
        try:
            note_data = json.loads(values["notes"])
            draft_id = note_data.get("gmail_draft_id")
            if draft_id:
                gmail_service.users().drafts().send(
                    userId="me",
                    body={"id": draft_id},
                ).execute()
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
                _send_email(gmail_service, message)
        except Exception as error:
            note_data["last_error"] = f"{type(error).__name__}: {error}"
            if not note_data.get("kind") or not note_data.get("reference"):
                note_data["previous_notes"] = values["notes"]
            write_student_row(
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

        note_data["sent_log_recorded"] = True
        write_student_row(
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
        append_sent_log_row(
            services.spreadsheet,
            all_rows[0],
            all_rows[row_number - 1],
        )
        worksheet.delete_rows(row_number)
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
        print(
            'No approved staged rows found. Set the row Status to exactly '
            '"Approved" to create a draft.'
        )
        return

    print("Approved certificates to draft:")
    for row_number, values in candidates:
        print(
            f"  Row {row_number}: {values['student name']} "
            f"<{values['email']}> [{values['status']}]"
        )

    sender = env_value("GMAIL_SENDER")
    if not sender:
        raise ValueError("Set GMAIL_SENDER before running the draft command.")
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
            write_student_row(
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


def delete_staged_drafts(services: Services) -> None:
    students_worksheet, student_rows, _, _ = load_students(services.spreadsheet)
    sent_log_worksheet = services.spreadsheet.worksheet(SENT_LOG_SHEET)
    sent_log_rows = sent_log_worksheet.get_all_values()
    references: dict[str, list[tuple[Any, int, int, dict[str, Any], str]]] = {}

    for tab_name, worksheet, rows in (
        ("Students", students_worksheet, student_rows),
        (SENT_LOG_SHEET, sent_log_worksheet, sent_log_rows),
    ):
        if not rows:
            continue
        indexes = {
            header.strip().casefold(): index
            for index, header in enumerate(rows[0])
        }
        if "notes" not in indexes:
            raise ValueError(f"{tab_name} tab is missing the Notes column.")
        name_index = indexes.get("student name")
        email_index = indexes.get("email")
        notes_index = indexes["notes"]
        for row_number, row in enumerate(rows[1:], start=2):
            if notes_index >= len(row) or not row[notes_index].strip():
                continue
            try:
                note_data = json.loads(row[notes_index])
            except json.JSONDecodeError as error:
                print(f"Skipping {tab_name} row {row_number}: Notes is not valid JSON ({error}).")
                continue
            if not isinstance(note_data, dict):
                print(f"Skipping {tab_name} row {row_number}: Notes is not a JSON object.")
                continue
            draft_id = note_data.get("gmail_draft_id")
            if not isinstance(draft_id, str) or not draft_id.strip():
                continue
            draft_id = draft_id.strip()
            name = (
                row[name_index].strip()
                if name_index is not None and name_index < len(row)
                else ""
            )
            email = (
                row[email_index].strip()
                if email_index is not None and email_index < len(row)
                else ""
            )
            recipient = f"{name} <{email}>" if name and email else name or email
            recipient = recipient or f"{tab_name} row {row_number}"
            references.setdefault(draft_id, []).append(
                (worksheet, row_number, notes_index, note_data, recipient)
            )

    if not references:
        print("No system-created Gmail drafts are recorded in Students or Sent Log.")
        return

    print(f"System-created Gmail drafts recorded in the Sheet: {len(references)}")
    for draft_id, entries in references.items():
        print(f"  {entries[0][4]} (draft {draft_id})")
    try:
        confirmation = input('Type DELETE DRAFTS to remove these drafts: ').strip()
    except EOFError:
        print("No confirmation received; no drafts were deleted.")
        return
    if confirmation != "DELETE DRAFTS":
        print("Confirmation not provided; no drafts were deleted.")
        return

    gmail_service = authenticate_gmail()
    drafts = gmail_service.users().drafts()
    deleted_count = 0
    for draft_id, entries in references.items():
        try:
            drafts.delete(userId="me", id=draft_id).execute()
        except HttpError as error:
            if error.resp.status != 404:
                raise
            print(f"Draft {draft_id} was already absent from Gmail; clearing its Sheet reference.")
        else:
            print(f"Deleted draft {draft_id}.")

        deleted_count += 1
        for worksheet, row_number, notes_index, note_data, _recipient in entries:
            note_data.pop("gmail_draft_id", None)
            worksheet.update_cell(
                row_number,
                notes_index + 1,
                json.dumps(note_data, ensure_ascii=False),
            )

    print(f"Draft cleanup complete: {deleted_count} deleted or already absent.")
