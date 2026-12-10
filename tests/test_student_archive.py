import json
import unittest
import uuid
from unittest.mock import MagicMock, Mock, patch

from cert_dispatch import student_archive


HEADERS = ["Student Name", "Status", "Record ID"]
INDEXES = {"student name": 0, "status": 1, "record id": 2}
EXISTING_ID = "2bf7769c-06ea-44a7-9507-6dcc7cbd00a1"
DELETED_ID = "7d57a494-3bf7-4af6-94b6-a3d070b18e7c"


class StudentArchiveTests(unittest.TestCase):
    def test_deleted_row_is_restored_with_its_original_status(self) -> None:
        rows = [
            HEADERS,
            ["Existing Student", "Sent", EXISTING_ID],
        ]
        restored = ["Deleted Student", "Approved", DELETED_ID]
        worksheet = Mock()
        with (
            patch.object(
                student_archive,
                "_read_archived_rows",
                return_value=[
                    (DELETED_ID, {"headers": HEADERS, "values": restored}),
                ],
            ),
            patch.object(student_archive, "_save_rows") as save_rows,
        ):
            result = student_archive.sync_student_rows(worksheet, rows, INDEXES)

        self.assertEqual(result[-1], restored)
        worksheet.append_row.assert_called_once_with(
            restored,
            value_input_option="RAW",
        )
        save_rows.assert_called_once_with(HEADERS, rows[1:])

    def test_sent_log_record_is_not_restored_to_students(self) -> None:
        rows = [HEADERS]
        worksheet = Mock()
        with (
            patch.object(
                student_archive,
                "_read_archived_rows",
                return_value=[
                    (DELETED_ID, {"headers": HEADERS, "values": ["Sent Student", "Sent", DELETED_ID]}),
                ],
            ),
            patch.object(student_archive, "_save_rows") as save_rows,
        ):
            result = student_archive.sync_student_rows(
                worksheet,
                rows,
                INDEXES,
                sent_log_ids={DELETED_ID},
            )

        self.assertEqual(result, [HEADERS])
        worksheet.append_row.assert_not_called()
        save_rows.assert_called_once_with(HEADERS, [])

    def test_restore_maps_custom_and_duplicate_headers_without_losing_columns(self) -> None:
        restored = student_archive._restore_row(
            {
                "headers": ["Name", "Extra", "Extra", "", "Record ID"],
                "values": ["Student", "first", "second", "unnamed", EXISTING_ID],
            },
            ["Extra", "Name", "Extra", "", "New Column", "Record ID"],
        )

        self.assertEqual(
            restored,
            ["first", "Student", "second", "unnamed", "", EXISTING_ID],
        )

    def test_missing_record_id_is_assigned_once_and_saved(self) -> None:
        rows = [HEADERS, ["New Student", "Pending", ""]]
        new_id = uuid.UUID("de0121a3-77af-4e56-a960-ae7e43ec6ea7")
        worksheet = Mock()
        with (
            patch.object(student_archive, "_read_archived_rows", return_value=[]) as read_rows,
            patch.object(student_archive, "_save_rows") as save_rows,
            patch.object(student_archive.uuid, "uuid4", return_value=new_id) as generate_id,
        ):
            student_archive.sync_student_rows(worksheet, rows, INDEXES)
            assigned_id = rows[1][2]
            read_rows.return_value = [
                (assigned_id, {"headers": HEADERS, "values": rows[1]}),
            ]
            student_archive.sync_student_rows(worksheet, rows, INDEXES)

        self.assertEqual(assigned_id, str(new_id))
        self.assertEqual(rows[1][2], assigned_id)
        generate_id.assert_called_once()
        worksheet.update.assert_called_once_with(
            [["New Student", "Pending", assigned_id]],
            "A2",
            value_input_option="RAW",
        )
        self.assertEqual(save_rows.call_count, 2)

    def test_duplicate_record_ids_fail_without_overwriting_archive(self) -> None:
        rows = [
            HEADERS,
            ["First Student", "Pending", EXISTING_ID.upper()],
            ["Second Student", "Approved", EXISTING_ID],
        ]
        worksheet = Mock()
        with (
            patch.object(student_archive, "_read_archived_rows", return_value=[]),
            patch.object(student_archive, "_save_rows") as save_rows,
        ):
            with self.assertRaisesRegex(ValueError, "Duplicate Record ID"):
                student_archive.sync_student_rows(worksheet, rows, INDEXES)

        worksheet.update.assert_not_called()
        save_rows.assert_not_called()

    def test_unavailable_archive_stops_before_sheet_changes(self) -> None:
        worksheet = Mock()
        rows = [HEADERS, ["Student", "Pending", ""]]
        with (
            patch.object(
                student_archive,
                "_read_archived_rows",
                side_effect=RuntimeError("database unavailable"),
            ),
            patch.object(student_archive, "_save_rows") as save_rows,
        ):
            with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                student_archive.sync_student_rows(worksheet, rows, INDEXES)

        worksheet.update.assert_not_called()
        worksheet.append_row.assert_not_called()
        save_rows.assert_not_called()
        self.assertEqual(rows[1][2], "")

    def test_database_connection_error_is_reported_as_fail_closed(self) -> None:
        with (
            patch.object(student_archive, "_database_url", return_value="postgresql://test"),
            patch.object(
                student_archive.psycopg,
                "connect",
                side_effect=student_archive.psycopg.OperationalError("connection refused"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "Neon student archive is unavailable"):
                student_archive._read_archived_rows()

    def test_archive_upserts_full_row_snapshot(self) -> None:
        connection = MagicMock()
        cursor = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        with (
            patch.object(student_archive, "_database_url", return_value="postgresql://test"),
            patch.object(student_archive.psycopg, "connect", return_value=connection),
        ):
            student_archive.archive_student_row(
                HEADERS,
                ["Example Student", "Approved", EXISTING_ID],
            )

        cursor.executemany.assert_called_once()
        statement, records = cursor.executemany.call_args.args
        self.assertIn("ON CONFLICT (record_id) DO UPDATE", statement)
        saved = json.loads(records[0][1])
        self.assertEqual(saved, {
            "headers": HEADERS,
            "values": ["Example Student", "Approved", EXISTING_ID],
        })


if __name__ == "__main__":
    unittest.main()
