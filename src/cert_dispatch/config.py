"""Command-line options and local environment configuration."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stage student certificates and send only after the configured approval checks."
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("init", "stage", "draft", "delete-drafts", "send", "publish-registry"),
        help="Action to run.",
    )
    legacy_actions = parser.add_mutually_exclusive_group()
    legacy_actions.add_argument(
        "--init",
        dest="legacy_action",
        action="store_const",
        const="init",
        help=argparse.SUPPRESS,
    )
    legacy_actions.add_argument(
        "--stage",
        dest="legacy_action",
        action="store_const",
        const="stage",
        help=argparse.SUPPRESS,
    )
    legacy_actions.add_argument(
        "--draft",
        dest="legacy_action",
        action="store_const",
        const="draft",
        help=argparse.SUPPRESS,
    )
    legacy_actions.add_argument(
        "--delete-drafts",
        dest="legacy_action",
        action="store_const",
        const="delete-drafts",
        help=argparse.SUPPRESS,
    )
    legacy_actions.add_argument(
        "--send",
        dest="legacy_action",
        action="store_const",
        const="send",
        help=argparse.SUPPRESS,
    )
    legacy_actions.add_argument(
        "--publish-registry",
        dest="legacy_action",
        action="store_const",
        const="publish-registry",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if args.command and args.legacy_action:
        parser.error("Choose either a command or a legacy action flag, not both.")
    args.action = args.command or args.legacy_action
    return args


def _env_path() -> Path:
    return Path(__file__).resolve().parents[2] / ".env"


def load_env() -> None:
    load_dotenv(_env_path(), override=True)


def env_value(key: str) -> str:
    return os.getenv(key, "").strip()
