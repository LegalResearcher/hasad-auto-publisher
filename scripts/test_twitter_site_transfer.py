import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import telegram_source as source  # noqa: E402


class TwitterSiteTransferTests(unittest.TestCase):
    def make_item(self, text, private=False, editor=True):
        item = {
            "title": text.splitlines()[0],
            "raw_body": text,
            "_telegram_original_raw_text": text,
            "_telegram_source": True,
            "_telegram_editor_channel": editor,
        }
        if private:
            item["_telegram_private_source"] = True
        return item

    def test_enabled_editor_post_with_red_marker_enters_verbatim_urgent_route(self):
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

    def test_strip_links_removes_all_links_and_keeps_text(self):
        text = "خبر عاجل https://example.com/a?x=1 تفاصيل\nhttps://t.me/c/123/45\nt.me/hasadalyoum\nسطر أخير"
        self.assertEqual(source.strip_links(text), "خبر عاجل تفاصيل\nسطر أخير")

    def test_red_marker_alone_on_first_line_is_removed(self):
        item = self.make_item("🔴\nنص الخبر")
        routed = source.apply_twitter_site_transfer_mode([item], enabled=True)
        self.assertEqual(routed[0]["_telegram_original_raw_text"], "تويتر\nنص الخبر")

    def test_red_marker_followed_by_colon_still_routes_to_breaking(self):
        for raw in ("🔴: عاجل خبر", "🔴 : عاجل خبر"):
            routed = source.apply_twitter_site_transfer_mode([self.make_item(raw)], enabled=True)
            self.assertEqual(
                source.extract_twitter_urgent_body(routed[0]["_telegram_original_raw_text"]),
                "عاجل خبر",
            )

    def test_disabled_mode_leaves_red_marker_on_existing_publish_path(self):
        item = self.make_item("🔴 صنعاء: خبر عاجل")

        routed = source.apply_twitter_site_transfer_mode([item], enabled=False)

        self.assertIs(routed[0], item)
        self.assertEqual(routed[0]["_telegram_original_raw_text"], "🔴 صنعاء: خبر عاجل")

    def test_only_editor_posts_with_leading_marker_are_routed(self):
        ordinary = self.make_item("خبر عادي يبدأ بلا علامة")
        marked_later = self.make_item("تفاصيل الخبر\n🔴 ليست في البداية")
        other_channel = self.make_item("🔴 خبر من القناة الأصلية", editor=False)
        private = self.make_item("🔴 رسالة خاصة موجودة مسبقًا", private=True)

        routed = source.apply_twitter_site_transfer_mode(
            [ordinary, marked_later, other_channel, private], enabled=True
        )

        self.assertEqual(routed, [ordinary, marked_later, other_channel, private])

    def test_channel_parser_marks_editor_channel_for_routing(self):
        update = {
            "update_id": 20,
            "channel_post": {
                "message_id": 15,
                "date": 1790360000,
                "chat": {"id": -1004304574424},
                "text": "🔴 عاجل\nنص الخبر",
            },
        }
        with mock.patch.dict(os.environ, {"TELEGRAM_EDITOR_CHAT_ID": "-1004304574424"}):
            item = source._to_news_item(update, {"-1009876543210", "-1004304574424"})

        self.assertTrue(item["_telegram_editor_channel"])
        self.assertEqual(item["_telegram_chat_id"], "-1004304574424")

    def test_toggle_state_is_read_from_dedicated_breaking_news_setting(self):
        response = mock.Mock()
        response.json.return_value = [{"enabled": True}]
        with mock.patch.dict(os.environ, {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_KEY": "test-service-key",
        }), mock.patch.object(source.requests, "get", return_value=response) as get:
            self.assertTrue(source.is_twitter_site_transfer_enabled())

        self.assertEqual(
            get.call_args.kwargs["params"]["setting_key"],
            "eq.hasad_editor_breaking_news_enabled",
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
