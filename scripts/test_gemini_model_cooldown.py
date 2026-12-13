import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("bot", ROOT / "hasad_news_bot_fixed.py")
bot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bot)
from gemini_key_runtime import GeminiKeyRuntime


class FakeRuntime(GeminiKeyRuntime):
    """In-memory stand-in for the Supabase RPCs."""

    def __init__(self, broken=False):
        super().__init__("http://x", "k")
        self.cooling, self.key_cooled, self.leases, self.broken = {}, set(), {}, broken

    def _rpc(self, name, p):
        if name == "claim_gemini_key":
            for k in p["p_key_ids"]:
                if k not in self.key_cooled and k not in self.leases:
                    self.leases[k] = "t"
                    return [{"key_id": k, "lease_token": "t"}]
            return []
        if name == "release_gemini_key":
            assert self.leases.pop(p["p_key_id"]) == p["p_lease_token"]
            if p["p_cooldown_seconds"]:
                self.key_cooled.add(p["p_key_id"])
            return True
        if self.broken:
            raise RuntimeError("table down")
        key = p["p_secret_name"]
        if name == "get_gemini_model_cooldowns":
            return [{"model_name": m, "cooldown_until": t} for (k, m), t in self.cooling.items() if k == key]
        if name == "record_gemini_model_429":
            self.cooling[(key, p["p_model_name"])] = "z"
            return [{"cooldown_until": "z"}]
        self.cooling.pop((key, p["p_model_name"]), None)


KID = GeminiKeyRuntime.key_id


class CooldownTests(unittest.TestCase):
    def run_calls(self, runtime, outcomes, keys=("a", "b")):
        seen = []

        def fake(prompt, schema=None, timeout_seconds=None):
            pair = (bot.current_key(), bot.current_model())
            seen.append(pair)
            exc = outcomes(pair)
            if exc:
                raise exc
            return "ok"

        with mock.patch.multiple(bot, KEY_RUNTIME=runtime, KEY_GROUPS=[list(keys)],
                                 MODEL_CASCADE=["m1", "m2"], call_gemini=fake,
                                 _current_group_idx=0, _current_key_idx=0, _model_stage_idx=0):
            try:
                result = bot.call_with_rotation("p")
            except Exception as exc:
                result = exc
        self.assertEqual(runtime.leases, {}, "lease leaked")
        return result, seen

    def test_429_cools_only_that_pair(self):
        rt = FakeRuntime()
        result, seen = self.run_calls(rt, lambda p: bot.RateLimited() if p == ("a", "m1") else None)
        self.assertEqual(result, "ok")
        self.assertEqual(set(rt.cooling), {(KID("a"), "m1")})
        self.assertFalse(rt.key_cooled)
        self.assertEqual(seen, [("a", "m1"), ("a", "m2")])

    def test_cooled_key_skipped_while_another_has_healthy_model(self):
        rt = FakeRuntime()
        rt.cooling = {(KID("a"), "m1"): "z", (KID("a"), "m2"): "z"}
        result, seen = self.run_calls(rt, lambda p: None)
        self.assertEqual(seen, [("b", "m1")])

    def test_last_resort_when_everything_cooled(self):
        rt = FakeRuntime()
        rt.cooling = {(KID(k), m): t for k in "ab" for m, t in (("m1", "2"), ("m2", "1"))}
        result, seen = self.run_calls(rt, lambda p: None)
        self.assertEqual((result, seen), ("ok", [("a", "m2")]))
        self.assertNotIn((KID("a"), "m2"), rt.cooling)

    def test_all_429_tries_each_pair_once_and_raises(self):
        result, seen = self.run_calls(FakeRuntime(), lambda p: bot.RateLimited())
        self.assertIsInstance(result, bot.RateLimited)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(seen), 4)

    def test_403_still_cools_whole_key(self):
        rt = FakeRuntime()
        result, seen = self.run_calls(rt, lambda p: bot.KeyForbidden() if p[0] == "a" else None)
        self.assertEqual(rt.key_cooled, {KID("a")})
        self.assertEqual(seen, [("a", "m1"), ("b", "m1")])

    def test_model_table_failure_does_not_stop_publishing(self):
        result, _ = self.run_calls(FakeRuntime(broken=True),
                                   lambda p: bot.RateLimited() if p[1] == "m1" else None)
        self.assertEqual(result, "ok")


if __name__ == "__main__":
    unittest.main()
