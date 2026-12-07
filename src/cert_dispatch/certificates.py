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
            if certificate.drive_file_id:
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
    canva_client = None
    if template_path is None:
        if not env_value("DRIVE_ARCHIVE_FOLDER_ID"):
            raise ValueError(
                "Set DRIVE_ARCHIVE_FOLDER_ID to a folder in a Shared Drive where the "
                "service account can add files."
            )
        canva_client = CanvaClient.from_environment()
        canva_client.validate_design_template(template_value)

    STAGING_FOLDER.mkdir(exist_ok=True)
    staged_status = (
        "Pending Approval"
        if settings["HUMAN_IN_THE_LOOP"] == "TRUE"
        else "Ready to Send"
    )
    for student in students:
        output_name = f"{student.row_number}_{clean_filename(student.name)}_Certificate.pdf"
        output = STAGING_FOLDER / output_name
        if template_path is None:
            if canva_client is None:
                raise RuntimeError("Canva client was not initialized for the design template.")
            canva_client.export_design_to_pdf(
                template_value,
                student.name,
                output,
            )
            drive_file_id = archive_pdf(services.drive, output)
            if not drive_file_id:
                raise RuntimeError("Canva-generated PDF was not uploaded to Google Drive.")
            notes = _stage_metadata("drive", drive_file_id, output.name)
        else:
            working_copy = STAGING_FOLDER / (
                f"{student.row_number}_{clean_filename(student.name)}{template_path.suffix.lower()}"
            )
            shutil.copy2(template_path, working_copy)
            if template_path.suffix.lower() == ".docx":
                _replace_docx_placeholders(working_copy, student)
            else:
                _replace_pptx_placeholders(working_copy, student)
            _convert_office_to_pdf(working_copy, output)
            working_copy.unlink(missing_ok=True)
            drive_file_id = archive_pdf(services.drive, output)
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
