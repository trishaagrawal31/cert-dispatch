"""Certificate matching, template rendering, and staging workflows."""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import gspread
import pytesseract
from docx2pdf import convert as convert_docx_to_pdf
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

from .canva import CanvaClient
from .config import env_value
from .credentials import make_qr_png, new_credential_id, stamp_pdf, verify_url
from .google_services import (
    archive_pdf,
    collect_existing_certificates,
    load_settings,
    load_students,
    record_unmatched,
    write_student_row,
)
from .models import MATCH_THRESHOLD, STAGING_FOLDER, CertificateFile, Services, Student
from .utils import clean_filename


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
        return "\n".join(
            pytesseract.image_to_string(frame) for frame in ImageSequence.Iterator(image)
        )


def match_student(text: str, students: Sequence[Student]) -> tuple[Student | None, int]:
    normalized_text = " ".join(text.casefold().split())
    if not normalized_text:
        return None, 0
    scored = sorted(
        (
            (
                fuzz.partial_ratio(
                    " ".join(student.name.casefold().split()),
                    normalized_text,
                ),
                student,
            )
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


def _credential_row(student: Student) -> dict[str, str]:
    return {"Credential ID": student.values.get("credential id", "")}


def _credentials_enabled(settings: dict[str, str]) -> bool:
    return settings.get("CREDENTIALS_ENABLED", "TRUE").strip().upper() == "TRUE"


def _ensure_credential_id(
    row: dict[str, str],
    settings: dict[str, str],
    all_rows: list[list[str]],
    indexes: dict[str, int],
) -> str:
    credential_id = row.get("Credential ID", "")
    if not credential_id.strip():
        credential_index = indexes["credential id"]
        credential_id = new_credential_id(
            settings["CREDENTIAL_PREFIX"],
            (
                values[credential_index]
                for values in all_rows[1:]
                if credential_index < len(values)
            ),
        )
        row["Credential ID"] = credential_id
    return credential_id


def attach_credential(
    row: dict[str, str],
    pdf_path: Path,
    settings: dict[str, str],
    all_rows: list[list[str]],
    indexes: dict[str, int],
    *,
    draw_qr: bool = True,
    y_from_top: bool = False,
) -> None:
    if not _credentials_enabled(settings):
        return

    credential_id = _ensure_credential_id(row, settings, all_rows, indexes)
    url = verify_url(settings["VERIFY_BASE_URL"], credential_id)
    stamp_pdf(
        pdf_path,
        pdf_path,
        url,
        x_mm=float(settings["QR_X_MM"]),
        y_mm=float(settings["QR_Y_MM"]),
        size_mm=float(settings["QR_SIZE_MM"]),
        qr_color=settings.get("QR_COLOR", "WHITE"),
        draw_qr=draw_qr,
        y_from_top=y_from_top,
    )
    row["Verify URL"] = url


def _replace_docx_placeholders(
    path: Path,
    student: Student,
    credential_id: str = "",
) -> None:
    if Document is None:
        raise RuntimeError("python-docx is required to edit DOCX templates.")
    document = Document(str(path))
    replacements = _replacements(student)
    if credential_id:
        replacements["{{Credential ID}}"] = credential_id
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


def _replace_pptx_placeholders(
    path: Path,
    student: Student,
    credential_id: str = "",
) -> None:
    if Presentation is None:
        raise RuntimeError("python-pptx is required to edit PPTX templates.")
    presentation = Presentation(str(path))
    replacements = _replacements(student)
    if credential_id:
        replacements["{{Credential ID}}"] = credential_id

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
            [
                office,
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(target.parent),
                str(source),
            ],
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


def _stage_metadata(location: str, reference: str, filename: str) -> str:
    return json.dumps(
        {"kind": location, "reference": reference, "filename": filename},
        ensure_ascii=False,
    )


def _copy_certificate_as_pdf(source: Path, target: Path) -> None:
    if source.suffix.lower() == ".pdf":
        shutil.copy2(source, target)
        return

    from PIL import Image, ImageSequence

    with Image.open(source) as image:
        frames = [frame.convert("RGB") for frame in ImageSequence.Iterator(image)]
        if not frames:
            raise ValueError(f"Image certificate contains no frames: {source}")
        frames[0].save(target, format="PDF", save_all=True, append_images=frames[1:])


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
    staged_status = (
        "Pending Approval"
        if settings["HUMAN_IN_THE_LOOP"] == "TRUE"
        else "Ready to Send"
    )
    credentials_enabled = _credentials_enabled(settings)
    if credentials_enabled:
        STAGING_FOLDER.mkdir(exist_ok=True)
    with collect_existing_certificates(settings, services.drive) as certificates:
        print(f"Found {len(certificates)} existing certificate file(s).")
        for certificate in certificates:
            try:
                text = extract_text(certificate)
            except Exception as error:
                text = f"Extraction failed: {type(error).__name__}: {error}"
                record_unmatched(services.spreadsheet, certificate.display_name, text)
                print(f"Could not read {certificate.display_name}: {error}")
                continue
            student, score = match_student(text, remaining)
            if student is None:
                record_unmatched(services.spreadsheet, certificate.display_name, text)
                print(f"Unmatched: {certificate.display_name} (score {score})")
                continue

            credential_row = _credential_row(student)
            if credentials_enabled:
                output = STAGING_FOLDER / (
                    f"{student.row_number}_{clean_filename(student.name)}_Certificate.pdf"
                )
                _copy_certificate_as_pdf(certificate.path, output)
                attach_credential(credential_row, output, settings, rows, indexes)
                notes = _stage_metadata("local", str(output.resolve()), output.name)
            elif certificate.drive_file_id:
                notes = _stage_metadata(
                    "drive",
                    certificate.drive_file_id,
                    certificate.display_name,
                )
            else:
                notes = _stage_metadata(
                    "local",
                    str(certificate.path.resolve()),
                    certificate.display_name,
                )
            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            write_student_row(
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
                    **(
                        {
                            "Credential ID": credential_row["Credential ID"],
                            "Verify URL": credential_row["Verify URL"],
                        }
                        if credentials_enabled
                        else {}
                    ),
                },
            )
            remaining.remove(student)
            print(
                f"Staged {certificate.display_name} for {student.name} "
                f"({score}%). Status: {staged_status}."
            )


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
        env_value("LOCAL_TEMPLATE_PATH")
        if location == "LOCAL"
        else env_value("CANVA_DESIGN_ID")
    )
    if not template_value:
        raise ValueError(
            "Set LOCAL_TEMPLATE_PATH for LOCAL generation or CANVA_DESIGN_ID for DRIVE generation."
        )
    template_path = Path(template_value).expanduser() if location == "LOCAL" else None
    if template_path is not None and not template_path.is_file():
        raise FileNotFoundError(f"Template file does not exist: {template_path}")
    if template_path is not None and template_path.suffix.lower() not in {".pptx", ".docx"}:
        raise ValueError("LOCAL_TEMPLATE_PATH must be a .pptx or .docx file.")
    credentials_enabled = _credentials_enabled(settings)
    canva_client = None
    canva_fields: set[str] = set()
    if template_path is None:
        if not env_value("DRIVE_ARCHIVE_FOLDER_ID"):
            raise ValueError(
                "Set DRIVE_ARCHIVE_FOLDER_ID to a folder in a Shared Drive where the "
                "service account can add files."
            )
        canva_client = CanvaClient.from_environment()
        canva_fields = canva_client.validate_design_template(template_value)
        if credentials_enabled and "QR_CODE" not in canva_fields:
            raise ValueError(
                "Canva must report an image data field named QR_CODE. Connect the QR image "
                "frame to this Bulk Create field; Canva generation does not add a PDF QR overlay."
            )
        print(f"Canva Autofill fields detected: {', '.join(sorted(canva_fields))}")

    STAGING_FOLDER.mkdir(exist_ok=True)
    staged_status = (
        "Pending Approval"
        if settings["HUMAN_IN_THE_LOOP"] == "TRUE"
        else "Ready to Send"
    )
    for student in students:
        credential_row = _credential_row(student)
        credential_id = (
            _ensure_credential_id(credential_row, settings, rows, indexes)
            if credentials_enabled
            else ""
        )
        output_name = f"{student.row_number}_{clean_filename(student.name)}_Certificate.pdf"
        output = STAGING_FOLDER / output_name
        if template_path is None:
            if canva_client is None:
                raise RuntimeError("Canva client was not initialized for the design template.")
            qr_asset_id = ""
            if credentials_enabled:
                verify_url_value = verify_url(settings["VERIFY_BASE_URL"], credential_id)
                credential_row["Verify URL"] = verify_url_value
                if "QR_CODE" in canva_fields:
                    qr_png = make_qr_png(
                        verify_url_value,
                        foreground_color=settings.get("QR_COLOR", "WHITE"),
                    )
                    print(
                        f"Uploading Canva QR image ({len(qr_png)} bytes) for "
                        f"{student.name}."
                    )
                    qr_asset_id = canva_client.upload_image_asset(
                        qr_png,
                        f"{credential_id}.png",
                    )
            canva_client.export_design_to_pdf(
                template_value,
                student.name,
                output,
                credential_id=(
                    credential_id if "CREDENTIAL_ID" in canva_fields else ""
                ),
                qr_asset_id=qr_asset_id,
            )
        else:
            working_copy = STAGING_FOLDER / (
                f"{student.row_number}_{clean_filename(student.name)}{template_path.suffix.lower()}"
            )
            shutil.copy2(template_path, working_copy)
            if template_path.suffix.lower() == ".docx":
                _replace_docx_placeholders(working_copy, student, credential_id)
            else:
                _replace_pptx_placeholders(working_copy, student, credential_id)
            _convert_office_to_pdf(working_copy, output)
            working_copy.unlink(missing_ok=True)

        if credentials_enabled:
            attach_credential(
                credential_row,
                output,
                settings,
                rows,
                indexes,
                draw_qr=template_path is not None,
                y_from_top=template_path is None,
            )

        drive_file_id = archive_pdf(services.drive, output)
        if template_path is None and not drive_file_id:
            raise RuntimeError("Canva-generated PDF was not uploaded to Google Drive.")
        if template_path is None:
            notes = _stage_metadata("drive", drive_file_id, output.name)
        else:
            notes = _stage_metadata(
                "drive" if drive_file_id else "local",
                drive_file_id or str(output.resolve()),
                output.name,
            )

        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_student_row(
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
                **(
                    {
                        "Credential ID": credential_row["Credential ID"],
                        "Verify URL": credential_row["Verify URL"],
                    }
                    if credentials_enabled
                    else {}
                ),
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
