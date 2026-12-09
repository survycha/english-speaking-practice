import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pronounce_ai as ai


FAKE_KEY = "test-only-credential"
FEEDBACK = {"feedback": "重读关键词。", "next_task": {"type": "read_aloud", "text": "I walk after dinner."}}


class AISettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ai_settings.json"
        override = patch.object(ai, "SETTINGS_PATH", self.path)
        override.start()
        self.addCleanup(override.stop)

    def write_settings(self, value):
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def test_malformed_keyring_is_left_untouched(self):
        for keyrings in ([FAKE_KEY], {"deepseek": FAKE_KEY}, {"deepseek": [FAKE_KEY, False]}):
            with self.subTest(keyrings=keyrings):
                self.write_settings({"keyrings": keyrings})
                before = self.path.read_bytes()
                with self.assertRaises(ai.AIError) as error:
                    ai.select_provider("")
                self.assertEqual(error.exception.status, 422)
                self.assertEqual(self.path.read_bytes(), before)

    def test_both_legacy_forms_migrate(self):
        for legacy in ({"model": "deepseek-v4-pro", "api_key": FAKE_KEY, "effort": "high"},
                       {"provider": "deepseek", "keys": {"deepseek": FAKE_KEY},
                        "deepseek_model": "deepseek-v4-pro", "efforts": {"deepseek": "high"}}):
            with self.subTest(legacy=legacy):
                self.write_settings(legacy)
                status = ai.select_provider("deepseek")
                self.assertEqual(status["model"], "deepseek-v4-pro")
                self.assertEqual(status["providers"][0]["effort"], "high")
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                self.assertEqual(saved["keyrings"]["deepseek"], [FAKE_KEY])
                self.assertNotIn("api_key", saved)
                self.assertNotIn("keys", saved)

    def test_unknown_settings_survive_an_edit_without_exposing_credentials(self):
        settings = {
            "provider": "future",
            "keyrings": {"deepseek": [FAKE_KEY], "future": ["future-fake-first", "future-fake-second"]},
            "active_keys": {"deepseek": 0, "future": 1},
            "models": {"deepseek": "future-model", "future": "new-api"},
            "efforts": {"deepseek": "future-level", "future": "other"},
            "other_metadata": {"name": "keep", "escaped_value": "\ud800"},
        }
        self.write_settings(settings)
        status = ai.settings_status()
        self.assertEqual(status["provider"], "")
        self.assertEqual(status["providers"][0]["model"], "deepseek-flash")
        self.assertEqual(status["providers"][0]["effort"], "none")
        self.assertNotIn(FAKE_KEY, json.dumps(status))
        self.assertNotIn("future-fake", json.dumps(status))
        ai.select_provider("deepseek")
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved, dict(settings, provider="deepseek"))

    def test_unpaired_surrogate_is_rejected_as_a_provider_error(self):
        self.write_settings({"provider": "deepseek", "keyrings": {"deepseek": [FAKE_KEY]}})
        with patch.object(ai, "_completion", return_value=dict(FEEDBACK, feedback="坏字符\ud800")):
            with self.assertRaises(ai.AIError) as error:
                ai.generate_feedback("本次口语报告", {})
        self.assertEqual(error.exception.status, 502)

    def test_normal_unicode_and_selected_key_are_preserved(self):
        self.write_settings({
            "provider": "deepseek",
            "keyrings": {"deepseek": ["test-inactive-credential", FAKE_KEY]},
            "active_keys": {"deepseek": 1},
        })
        output = dict(FEEDBACK, feedback="继续练习 🎧")
        with patch.object(ai, "_completion", return_value=output) as completion:
            feedback = ai.generate_feedback("报告 " + FAKE_KEY, {"score": 61})
        self.assertEqual(feedback["feedback"], output["feedback"])
        self.assertEqual(completion.call_args.args[3], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, completion.call_args.args[4]["report"])


class ProviderResponseTests(unittest.TestCase):
    def test_registered_providers_keep_their_request_and_response_contracts(self):
        text = json.dumps(FEEDBACK)
        responses = {
            "chat": {"choices": [{"message": {"content": text}}]},
            "responses": {"status": "completed", "output": [
                {"type": "message", "content": [{"type": "output_text", "text": text}]},
            ]},
            "messages": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]},
            "gemini": {"candidates": [{"content": {"parts": [{"text": text}]}}]},
        }
        for provider, spec in ai.PROVIDERS.items():
            with self.subTest(provider=provider), patch.object(ai, "build_opener") as build:
                open_response = build.return_value.open
                open_response.return_value = BytesIO(json.dumps(responses[spec.protocol]).encode("utf-8"))
                self.assertEqual(ai._completion(provider, spec.default_model, spec.default_effort, FAKE_KEY, {}), FEEDBACK)
                request = open_response.call_args.args[0]
                self.assertIn(FAKE_KEY, json.dumps(dict(request.header_items())))
                if spec.protocol == "gemini":
                    self.assertTrue(request.full_url.endswith(f"/{spec.default_model}:generateContent"))
                else:
                    self.assertEqual(json.loads(request.data)["model"], spec.default_model)

    def test_deep_provider_json_is_reported_without_dropping_the_request(self):
        with patch.object(ai, "build_opener") as build:
            body = b"[" * 1500 + b"0" + b"]" * 1500
            build.return_value.open.return_value = BytesIO(body)
            with self.assertRaises(ai.AIError) as error:
                ai._completion("deepseek", "deepseek-flash", "none", FAKE_KEY, {})
        self.assertEqual(error.exception.status, 502)


if __name__ == "__main__":
    unittest.main()
