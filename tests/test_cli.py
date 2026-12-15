import unittest
from unittest.mock import patch

from cert_dispatch.config import parse_args


class CommandLineTests(unittest.TestCase):
    def test_accepts_simple_draft_command(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "draft"]):
            self.assertEqual(parse_args().action, "draft")

    def test_accepts_delete_drafts_command_and_legacy_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "delete-drafts"]):
            self.assertEqual(parse_args().action, "delete-drafts")
        with patch("sys.argv", ["cert-dispatch", "--delete-drafts"]):
            self.assertEqual(parse_args().action, "delete-drafts")

    def test_keeps_legacy_draft_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "--draft"]):
            self.assertEqual(parse_args().action, "draft")

    def test_rejects_command_combined_with_legacy_flag(self) -> None:
        with patch("sys.argv", ["cert-dispatch", "draft", "--stage"]):
            with self.assertRaises(SystemExit):
                parse_args()


if __name__ == "__main__":
    unittest.main()
