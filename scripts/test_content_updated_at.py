import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOT_DATA_DIR", "/tmp/hasad-auto-publisher-test-data")

import hasad_news_bot_fixed as publisher  # noqa: E402


class ContentUpdatedAtTests(unittest.TestCase):
    def test_insert_adds_editorial_timestamp_without_rewriting_source_dates(self):
        source_date = "2026-10-28T09:30:00+00:00"
        response = mock.Mock(status_code=201)
        record = {
            "id": "post-id",
            "title": "عنوان اختباري",
            "created_at": source_date,
            "published_at": source_date,
            "updated_at": source_date,
        }

        with (
            mock.patch.object(publisher, "sb_headers", return_value={}),
            mock.patch.object(publisher.requests, "post", return_value=response) as post,
        ):
            self.assertEqual(publisher.sb_insert(record), "post-id")

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["created_at"], source_date)
        self.assertEqual(payload["published_at"], source_date)
        self.assertEqual(payload["updated_at"], source_date)

        content_updated_at = datetime.fromisoformat(payload["content_updated_at"])
        self.assertIsNotNone(content_updated_at.tzinfo)
        self.assertEqual(content_updated_at.utcoffset(), timezone.utc.utcoffset(content_updated_at))


if __name__ == "__main__":
    unittest.main()
