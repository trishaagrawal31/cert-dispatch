"""Application command dispatcher."""
from __future__ import annotations

import sys
from pathlib import Path

from .certificates import stage
from .config import env_value, load_env, parse_args
from .credentials import build_registry
from .emailing import create_staged_drafts, delete_staged_drafts, send_staged
from .google_services import (
    authenticate,
    get_services,
    initialize_sheet,
    load_sent_log_rows,
    load_students,
)
from .models import Services


def publish_registry(services: Services) -> None:
    _, rows, _, indexes = load_students(services.spreadsheet)
    registry_fields = ("Status", "Credential ID")
    registry_rows = [
        {
            field: row[indexes[field.casefold()]].strip()
            if indexes[field.casefold()] < len(row)
            else ""
            for field in registry_fields
        }
        for row in rows[1:]
    ]
    sent_log_rows = load_sent_log_rows(services.spreadsheet)
    sent_log_indexes = {
        header.strip().casefold(): index
        for index, header in enumerate(sent_log_rows[0])
    }
    registry_rows.extend(
        {
            field: row[sent_log_indexes[field.casefold()]].strip()
            if sent_log_indexes[field.casefold()] < len(row)
            else ""
            for field in registry_fields
        }
        for row in sent_log_rows[1:]
    )
    output_directory = Path(env_value("VERIFY_SITE_DIR") or "verify-site").expanduser()
    output_path = output_directory / "registry.json"
    count = build_registry(registry_rows, output_path)
    print(
        f"Wrote {count} issued credentials to {output_path}. "
        "Commit and push the verification site to publish; run this again after sends "
        "or revocations."
    )


def main() -> None:
    args = parse_args()
    action = args.action
    load_env()
    client, drive = authenticate()
    sheet_id = env_value("GOOGLE_SHEET_ID")

    if action == "init" or not sheet_id:
        spreadsheet = initialize_sheet(client)
        if action == "init" or action is None:
            return
        services = Services(spreadsheet, drive)
    else:
        services = get_services(client, drive)

    if action == "stage":
        stage(services)
    elif action == "draft":
        create_staged_drafts(services)
    elif action == "delete-drafts":
        delete_staged_drafts(services)
    elif action == "send":
        send_staged(services)
    elif action == "publish-registry":
        publish_registry(services)
    elif action is None:
        raise SystemExit(
            "Choose a command: init, stage, draft, delete-drafts, send, or publish-registry."
        )


def run() -> None:
    try:
        main()
    except Exception as error:
        print(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1) from error
