"""Core data structures and application defaults."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import gspread


CREDENTIAL_HEADERS = ("Credential ID", "Verify URL")
STUDENT_ARCHIVE_HEADERS = ("Record ID",)
SENT_LOG_SHEET = "Sent Log"


STUDENTS_HEADERS = (
    "Student Name",
    "Email",
    "Course",
    "Status",
    "Matched File",
    "Match Score",
    "Timestamp",
    "Notes",
    *CREDENTIAL_HEADERS,
    *STUDENT_ARCHIVE_HEADERS,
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
    ("CREDENTIALS_ENABLED", "TRUE"),
    ("CREDENTIAL_PREFIX", "ARC"),
    ("VERIFY_BASE_URL", "https://<your-github-user>.github.io/airc-verify"),
    ("QR_X_MM", "221.5"),
    ("QR_Y_MM", "20.5"),
    ("QR_SIZE_MM", "17"),
    ("QR_COLOR", "WHITE"),
)


SUPPORTED_CERTIFICATES = {".pdf", ".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}


MATCH_THRESHOLD = 90


STAGING_FOLDER = Path(".certificate_staging")


GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
)


GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.compose",)


DEFAULT_GMAIL_SENDER_NAME = "AI & Robotics Center (AIRC)"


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
