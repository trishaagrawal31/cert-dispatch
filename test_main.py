import unittest
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import Mock

from googleapiclient.errors import HttpError

from main import _update_gmail_draft


class UpdateGmailDraftTests(unittest.TestCase):
    def test_recreates_draft_when_saved_draft_id_is_missing(self) -> None:
        gmail_service = Mock()
        not_found = HttpError(
            SimpleNamespace(status=404, reason="Not Found"),
            b'{"error":{"code":404,"message":"Requested entity was not found.",'
            b'"errors":[{"reason":"notFound"}]}}',
        )
        drafts = gmail_service.users.return_value.drafts.return_value
        drafts.update.return_value.execute.side_effect = not_found
        drafts.create.return_value.execute.return_value = {"id": "replacement-id"}

        draft_id, recreated = _update_gmail_draft(
            gmail_service,
            "missing-id",
            EmailMessage(),
        )

        self.assertEqual(draft_id, "replacement-id")
        self.assertTrue(recreated)
        drafts.create.assert_called_once()


if __name__ == "__main__":
    unittest.main()
