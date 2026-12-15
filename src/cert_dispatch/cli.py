"""Application command dispatcher."""
from __future__ import annotations

import sys

from .certificates import stage
from .config import env_value, load_env, parse_args
from .emailing import create_staged_drafts, delete_staged_drafts, send_staged
from .google_services import (
    authenticate,
    get_services,
    initialize_sheet,
)
from .models import Services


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
    elif action is None:
        raise SystemExit(
            "Choose a command: init, stage, draft, delete-drafts, or send."
        )


def run() -> None:
    try:
        main()
    except Exception as error:
        print(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1) from error
