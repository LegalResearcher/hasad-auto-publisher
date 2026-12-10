import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import telegram_source as source  # noqa: E402


class TwitterSiteTransferTests(unittest.TestCase):
    def make_item(self, text, private=False):
        item = {
            "title": text.splitlines()[0],
            "raw_body": text,
            "_telegram_original_raw_text": text,
            "_telegram_source": True,
        }
        if private:
            item["_telegram_private_source"] = True
        return item

    def test_enabled_red_marker_enters_existing_twitter_route_verbatim(self):
        item = self.make_item("🔴 صنعاء: خبر عاجل\nتفاصيل الخبر\nتذييل المصدر")

        routed = source.apply_twitter_site_transfer_mode([item], enabled=True)

        self.assertEqual(len(routed), 1)
        self.assertEqual(
            routed[0]["_telegram_original_raw_text"],
            "تويتر\nصنعاء: خبر عاجل\nتفاصيل الخبر\nتذييل المصدر",
        )
        self.assertEqual(
            source.extract_twitter_urgent_body(routed[0]["_telegram_original_raw_text"]),
            "صنعاء: خبر عاجل\nتفاصيل الخبر\nتذييل المصدر",
        )
        self.assertEqual(item["_telegram_original_raw_text"], "🔴 صنعاء: خبر عاجل\nتفاصيل الخبر\nتذييل المصدر")

    def test_disabled_mode_leaves_red_marker_on_existing_publish_path(self):
        item = self.make_item("🔴 صنعاء: خبر عاجل")

        routed = source.apply_twitter_site_transfer_mode([item], enabled=False)

        self.assertIs(routed[0], item)
        self.assertEqual(routed[0]["_telegram_original_raw_text"], "🔴 صنعاء: خبر عاجل")

    def test_only_channel_posts_with_leading_marker_are_routed(self):
        ordinary = self.make_item("خبر عادي يبدأ بلا علامة")
        marked_later = self.make_item("تفاصيل الخبر\n🔴 ليست في البداية")
        private = self.make_item("🔴 رسالة خاصة موجودة مسبقًا", private=True)

        routed = source.apply_twitter_site_transfer_mode(
            [ordinary, marked_later, private], enabled=True
        )

        self.assertEqual(routed, [ordinary, marked_later, private])

    def test_toggle_state_is_read_from_existing_supabase_control_row(self):
        response = mock.Mock()
        response.json.return_value = [{"enabled": True}]
        with mock.patch.dict(os.environ, {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_KEY": "test-service-key",
        }), mock.patch.object(source.requests, "get", return_value=response) as get:
            self.assertTrue(source.is_twitter_site_transfer_enabled())

        self.assertEqual(
            get.call_args.kwargs["params"]["setting_key"],
            "eq.twitter_forward_enabled",
        )

    def test_missing_toggle_row_defaults_to_disabled(self):
        response = mock.Mock()
        response.json.return_value = []
        with mock.patch.dict(os.environ, {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_KEY": "test-service-key",
        }), mock.patch.object(source.requests, "get", return_value=response):
            self.assertFalse(source.is_twitter_site_transfer_enabled())


if __name__ == "__main__":
    unittest.main()
