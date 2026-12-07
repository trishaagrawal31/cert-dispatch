import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cert_dispatch.google_services import collect_existing_certificates
from cert_dispatch.models import Services, Student


class GoogleServiceTests(unittest.TestCase):
    def test_student_model_and_local_certificate_collection(self) -> None:
        student = Student(2, {"student name": "Example Student", "email": "student@example.com"})
        self.assertEqual(student.name, "Example Student")

        services = Services(spreadsheet=object(), drive=object())
        with tempfile.TemporaryDirectory() as temporary_directory:
            certificate_path = Path(temporary_directory) / "existing.pdf"
            certificate_path.write_bytes(b"test")
            with patch.dict(
                os.environ,
                {"LOCAL_EXISTING_CERTS_FOLDER": temporary_directory},
            ):
                with collect_existing_certificates(
                    {"SOURCE_LOCATION": "LOCAL"},
                    services.drive,
                ) as certificates:
                    self.assertEqual(len(certificates), 1)
                    self.assertEqual(certificates[0].display_name, "existing.pdf")


if __name__ == "__main__":
    unittest.main()
