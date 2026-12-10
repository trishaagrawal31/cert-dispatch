"""Neon-backed archive and recovery for Students sheet rows."""
from __future__ import annotations

import json
import uuid
from typing import Any, Iterable, Sequence

import psycopg

from .config import env_value


_TABLE_NAME = "cert_dispatch_student_archive"


def _database_url() -> str:
    database_url = env_value("DATABASE_URL")
    if not database_url:
        raise ValueError(
            "Set DATABASE_URL to the Neon PostgreSQL connection string before using "
            "stage, draft, send, or publish-registry."
        )
    return database_url


def _ensure_table(cursor: Any) -> None:
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_TABLE_NAME} (
            record_id TEXT PRIMARY KEY,
            row_data JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _archive_unavailable_error() -> RuntimeError:
    return RuntimeError(
        "The Neon student archive is unavailable. The command stopped without "
        "skipping backup or recovery."
    )


def _read_archived_rows() -> list[tuple[str, dict[str, Any]]]:
    try:
        with psycopg.connect(_database_url()) as connection:
            with connection.cursor() as cursor:
                _ensure_table(cursor)
                cursor.execute(
                    f"SELECT record_id, row_data FROM {_TABLE_NAME} "
                    "ORDER BY created_at, record_id"
                )
                archived_rows = cursor.fetchall()
    except psycopg.Error as error:
        raise _archive_unavailable_error() from error

    result: list[tuple[str, dict[str, Any]]] = []
    for record_id, row_data in archived_rows:
        record_id = str(record_id)
        try:
            canonical_id = str(uuid.UUID(record_id))
        except ValueError as error:
            raise ValueError(
                f"Neon archive contains invalid Record ID {record_id!r}."
            ) from error
        if record_id != canonical_id:
            raise ValueError(
                f"Neon archive contains non-canonical Record ID {record_id!r}."
            )
        if isinstance(row_data, str):
            row_data = json.loads(row_data)
        if not isinstance(row_data, dict):
            raise ValueError(f"Archived row {record_id!r} has invalid row data.")
        result.append((record_id, row_data))
    return result


def _row_snapshot(headers: Sequence[str], row: Sequence[str]) -> dict[str, list[str]]:
    width = max(len(headers), len(row))
    padded_headers = [*headers, *("" for _ in range(width - len(headers)))]
    padded_row = [*row, *("" for _ in range(width - len(row)))]
    return {"headers": padded_headers, "values": padded_row}


def _save_rows(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    record_id_index = next(
        (index for index, header in enumerate(headers) if header.strip().casefold() == "record id"),
        None,
    )
    if record_id_index is None:
        raise ValueError("Students tab must have a Record ID column.")

    records: list[tuple[str, str]] = []
    for row in rows:
        record_id = row[record_id_index].strip() if record_id_index < len(row) else ""
        if not record_id:
            continue
        records.append(
            (
                record_id,
                json.dumps(_row_snapshot(headers, row), ensure_ascii=False),
            )
        )
    if not records:
        return

    try:
        with psycopg.connect(_database_url()) as connection:
            with connection.cursor() as cursor:
                _ensure_table(cursor)
                cursor.executemany(
                    f"""
                    INSERT INTO {_TABLE_NAME} (record_id, row_data)
                    VALUES (%s, %s::jsonb)
                    ON CONFLICT (record_id) DO UPDATE
                    SET row_data = EXCLUDED.row_data,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    records,
                )
    except psycopg.Error as error:
        raise _archive_unavailable_error() from error


def archive_student_rows(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
) -> None:
    _save_rows(headers, rows)


def archive_student_row(headers: Sequence[str], row: Sequence[str]) -> None:
    archive_student_rows(headers, [row])


def _restore_row(row_data: dict[str, Any], headers: Sequence[str]) -> list[str]:
    saved_headers = row_data.get("headers")
    saved_values = row_data.get("values")
    if not isinstance(saved_headers, list) or not isinstance(saved_values, list):
        raise ValueError("Archived student row must contain headers and values lists.")
    if len(saved_headers) != len(saved_values):
        raise ValueError("Archived student row has a mismatched header/value count.")

    saved_values_by_header: dict[str, list[str]] = {}
    for saved_header, value in zip(saved_headers, saved_values):
        key = str(saved_header).strip().casefold()
        if key:
            saved_values_by_header.setdefault(key, []).append(str(value))

    restored: list[str] = []
    for index, header in enumerate(headers):
        key = header.strip().casefold()
        if key:
            matching_values = saved_values_by_header.get(key, [])
            restored.append(matching_values.pop(0) if matching_values else "")
        elif index < len(saved_headers) and not str(saved_headers[index]).strip():
            restored.append(str(saved_values[index]))
        else:
            restored.append("")
    return restored


def sync_student_rows(
    worksheet: Any,
    rows: list[list[str]],
    indexes: dict[str, int],
    sent_log_ids: Iterable[str] = (),
) -> list[list[str]]:
    """Assign stable IDs, restore missing rows, and snapshot the current Sheet."""
    record_id_index = indexes.get("record id")
    if record_id_index is None:
        raise ValueError("Students tab must have a Record ID column.")
    headers = rows[0]
    sent_log_keys = {record_id.casefold() for record_id in sent_log_ids}
    archived_rows = _read_archived_rows()
    archived_by_id: dict[str, dict[str, Any]] = {}
    for record_id, row_data in archived_rows:
        key = record_id.casefold()
        if key in archived_by_id:
            raise ValueError(f"Duplicate Record ID {record_id} in Neon archive.")
        archived_by_id[key] = row_data

    present_ids: set[str] = set()
    pending_updates: list[tuple[int, list[str]]] = []
    for row_number, original_row in enumerate(rows[1:], start=2):
        row = list(original_row)
        row.extend([""] * (len(headers) - len(row)))
        record_id = row[record_id_index].strip()
        has_student_data = any(
            value.strip()
            for index, value in enumerate(row)
            if index != record_id_index
        )

        if not record_id and not has_student_data:
            continue
        if record_id:
            try:
                record_id = str(uuid.UUID(record_id))
            except ValueError as error:
                raise ValueError(
                    f"Students row {row_number} has invalid Record ID {record_id!r}; "
                    "Record IDs must be UUIDs."
                ) from error
        elif has_student_data:
            record_id = str(uuid.uuid4())
        else:
            raise ValueError(f"Students row {row_number} has a Record ID but no row data.")

        archived_data = archived_by_id.get(record_id.casefold())
        if not has_student_data:
            if archived_data is None:
                raise ValueError(
                    f"Students row {row_number} has Record ID {record_id} but no recoverable data."
                )
            row = _restore_row(archived_data, headers)

        if record_id.casefold() in present_ids:
            raise ValueError(f"Duplicate Record ID {record_id} in Students tab.")
        present_ids.add(record_id.casefold())
        row[record_id_index] = record_id
        if row != original_row:
            rows[row_number - 1] = row
            pending_updates.append((row_number, row))

    pending_appends: list[list[str]] = []
    for record_id, row_data in archived_rows:
        if record_id.casefold() in present_ids or record_id.casefold() in sent_log_keys:
            continue
        restored_row = _restore_row(row_data, headers)
        restored_row[record_id_index] = record_id
        pending_appends.append(restored_row)
        present_ids.add(record_id.casefold())

    for row_number, row in pending_updates:
        worksheet.update([row], f"A{row_number}", value_input_option="RAW")
    for restored_row in pending_appends:
        worksheet.append_row(restored_row, value_input_option="RAW")
        rows.append(restored_row)

    _save_rows(headers, rows[1:])
    return rows
