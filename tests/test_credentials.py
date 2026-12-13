import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader
import qrcode
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from cert_dispatch.credentials import (
    build_registry,
    make_qr_png,
    new_credential_id,
    stamp_pdf,
)


class CredentialUtilityTests(unittest.TestCase):
    def test_credential_ids_match_format_and_avoid_existing_ids(self) -> None:
        with patch(
            "cert_dispatch.credentials.secrets.choice",
            side_effect=["A"] * 52 + ["B"] * 26,
        ):
            first = new_credential_id("arc", [])
            second = new_credential_id("ARC", [first.lower()])

        pattern = r"^ARC-\d{4}-[0-9A-HJKMNP-TV-Z]{26}$"
        self.assertRegex(first, pattern)
        self.assertRegex(second, pattern)
        self.assertNotEqual(first, second)

    def test_qr_png_is_transparent_and_supports_white_or_black_modules(self) -> None:
        for color, expected_rgb in (
            ("WHITE", (255, 255, 255)),
            ("BLACK", (0, 0, 0)),
        ):
            with self.subTest(color=color):
                image = Image.open(
                    io.BytesIO(make_qr_png("https://verify.example/id", foreground_color=color))
                ).convert("RGBA")

                self.assertEqual(image.getpixel((0, 0))[3], 0)
                visible_colors = {
                    pixel[:3]
                    for _, pixel in image.getcolors(image.width * image.height)
                    if pixel[3] > 0
                }
                self.assertEqual(visible_colors, {expected_rgb})

        default_image = Image.open(
            io.BytesIO(make_qr_png("https://verify.example/id"))
        ).convert("RGBA")
        default_colors = {
            pixel[:3]
            for _, pixel in default_image.getcolors(
                default_image.width * default_image.height
            )
            if pixel[3] > 0
        }
        self.assertEqual(default_colors, {(255, 255, 255)})

        with self.assertRaisesRegex(ValueError, "must be WHITE or BLACK"):
            make_qr_png("https://verify.example/id", foreground_color="blue")

    def test_qr_uses_solid_square_modules(self) -> None:
        data = "https://verify.example/id"
        image = Image.open(io.BytesIO(make_qr_png(data))).convert("RGBA")
        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=12,
            border=4,
        )
        qr.add_data(data)
        qr.make(fit=True)
        modules = qr.get_matrix()
        border = 4
        finder_starts = (
            (border, border),
            (border, len(modules) - border - 7),
            (len(modules) - border - 7, border),
        )
        data_module = next(
            (row_index, column_index)
            for row_index, row in enumerate(modules)
            for column_index, module in enumerate(row)
            if module
            and not any(
                start_row <= row_index < start_row + 7
                and start_column <= column_index < start_column + 7
                for start_row, start_column in finder_starts
            )
        )
        row_index, column_index = data_module
        left, top = column_index * 12, row_index * 12

        self.assertEqual(image.getpixel((left, top)), (255, 255, 255, 255))
        self.assertEqual(image.getpixel((left + 6, top + 6)), (255, 255, 255, 255))

    def test_stamp_pdf_preserves_page_count_and_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "certificate.pdf"
            document = canvas.Canvas(str(path), pagesize=(300, 200))
            document.drawString(20, 100, "first page")
            document.showPage()
            document.setPageSize((400, 250))
            document.drawString(20, 100, "second page")
            document.save()

            original = PdfReader(str(path))
            original_sizes = [
                (float(page.mediabox.width), float(page.mediabox.height))
                for page in original.pages
            ]
            stamp_pdf(
                path,
                path,
                "https://verify.example/#ARC-2026-7K3QX9",
                x_mm=10,
                y_mm=10,
                size_mm=17,
            )

            stamped = PdfReader(str(path))
            stamped_sizes = [
                (float(page.mediabox.width), float(page.mediabox.height))
                for page in stamped.pages
            ]
            self.assertEqual(len(stamped.pages), len(original_sizes))
            self.assertEqual(stamped_sizes, original_sizes)
            xobjects = stamped.pages[0]["/Resources"]["/XObject"].get_object()
            self.assertTrue(
                any("/SMask" in image.get_object() for image in xobjects.values())
            )
            links = [
                annotation.get_object()
                for annotation in stamped.pages[0].annotations
                if annotation.get_object()["/Subtype"] == "/Link"
            ]
            self.assertEqual(len(links), 1)
            self.assertEqual(
                links[0]["/A"]["/URI"],
                "https://verify.example/#ARC-2026-7K3QX9",
            )
            expected_rect = (
                11.5 * mm,
                11.5 * mm,
                (11.5 + 17) * mm,
                (11.5 + 17) * mm,
            )
            for actual, expected in zip(links[0]["/Rect"], expected_rect):
                self.assertAlmostEqual(float(actual), expected, places=5)

    def test_stamp_pdf_can_add_a_link_without_drawing_another_qr(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "canva-certificate.pdf"
            document = canvas.Canvas(str(path), pagesize=(300, 200))
            document.drawString(20, 100, "Canva QR already present")
            document.save()

            stamp_pdf(
                path,
                path,
                "https://verify.example/#ARC-2026-7K3QX9",
                x_mm=10,
                y_mm=10,
                size_mm=17,
                draw_qr=False,
            )

            page = PdfReader(str(path)).pages[0]
            self.assertIn("Canva QR already present", page.extract_text())
            self.assertFalse(page.get("/Resources", {}).get("/XObject"))
            links = [
                annotation.get_object()
                for annotation in page.annotations
                if annotation.get_object()["/Subtype"] == "/Link"
            ]
            self.assertEqual(len(links), 1)
            self.assertEqual(
                links[0]["/A"]["/URI"],
                "https://verify.example/#ARC-2026-7K3QX9",
            )

    def test_stamp_pdf_converts_top_origin_anchor_for_link(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "canva-certificate.pdf"
            document = canvas.Canvas(str(path), pagesize=(300, 200))
            document.drawString(20, 100, "Canva QR already present")
            document.save()

            stamp_pdf(
                path,
                path,
                "https://verify.example/#ARC-2026-7K3QX9",
                x_mm=10,
                y_mm=30,
                size_mm=17,
                draw_qr=False,
                y_from_top=True,
            )

            page = PdfReader(str(path)).pages[0]
            link = next(
                annotation.get_object()
                for annotation in page.annotations
                if annotation.get_object()["/Subtype"] == "/Link"
            )
            expected_bottom = 200 - 30 * mm + 1.5 * mm
            expected_rect = (
                11.5 * mm,
                expected_bottom,
                (11.5 + 17) * mm,
                expected_bottom + 17 * mm,
            )
            for actual, expected in zip(link["/Rect"], expected_rect):
                self.assertAlmostEqual(float(actual), expected, places=5)

    def test_registry_only_publishes_sent_and_revoked_with_hashed_ids(self) -> None:
        rows = [
            {
                "Credential ID": "ARC-2026-SENT01",
                "Student Name": "Sent Student",
                "Course": "Robotics",
                "Status": "Sent",
                "Timestamp": "2026-12-10T10:00:00+00:00",
                "Email": "sent@example.com",
            },
            {
                "Credential ID": "ARC-2026-REVOKE",
                "Student Name": "Revoked Student",
                "Course": "AI",
                "Status": "Revoked",
                "Timestamp": "2026-12-09T10:00:00+00:00",
                "Email": "revoked@example.com",
            },
            {
                "Credential ID": "ARC-2026-PENDING",
                "Student Name": "Pending Student",
                "Course": "Robotics",
                "Status": "Approved",
                "Timestamp": "2026-12-08T10:00:00+00:00",
            },
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "registry.json"
            count = build_registry(rows, output)
            contents = output.read_text(encoding="utf-8")

        registry = json.loads(contents)
        records = registry["records"]
        sent_key = hashlib.sha256(b"ARC-2026-SENT01").hexdigest()
        revoked_key = hashlib.sha256(b"ARC-2026-REVOKE").hexdigest()
        self.assertEqual(count, 2)
        self.assertEqual(set(records), {sent_key, revoked_key})
        self.assertEqual(records[sent_key]["status"], "valid")
        self.assertEqual(records[revoked_key]["status"], "revoked")
        self.assertEqual(set(records[sent_key]), {"status"})
        self.assertEqual(set(records[revoked_key]), {"status"})
        self.assertNotIn("ARC-2026-SENT01", contents)
        self.assertNotIn("sent@example.com", contents)
        self.assertNotIn("Sent Student", contents)
        self.assertNotIn('"course"', contents)
        self.assertNotIn('"issued"', contents)
        self.assertNotIn("Pending Student", contents)


if __name__ == "__main__":
    unittest.main()
