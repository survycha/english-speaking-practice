import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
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
        self.assertEqual(saved, dict(settings, provider="deepseek", history_enabled=True))

    def test_unpaired_surrogate_is_rejected_as_a_provider_error(self):
        self.write_settings({"provider": "deepseek", "keyrings": {"deepseek": [FAKE_KEY]}})
        with patch.object(ai, "_completion", return_value=dict(FEEDBACK, feedback="坏字符\ud800")):
            with self.assertRaises(ai.AIError) as error:
                ai.generate_feedback({"score": 61}, {})
        self.assertEqual(error.exception.status, 502)

    def test_normal_unicode_and_selected_key_are_preserved(self):
        self.write_settings({
            "provider": "deepseek",
            "keyrings": {"deepseek": ["test-inactive-credential", FAKE_KEY]},
            "active_keys": {"deepseek": 1},
        })
        output = dict(FEEDBACK, feedback="继续练习 🎧")
        with patch.object(ai, "_completion", return_value=output) as completion:
            feedback = ai.generate_feedback({"transcribe": "测试 " + FAKE_KEY, "score": 61}, {},
                                            goal="  准备英文面试 🎧 " + FAKE_KEY + "  ")
        self.assertEqual(feedback["feedback"], output["feedback"])
        self.assertEqual(completion.call_args.args[3], FAKE_KEY)
        current = completion.call_args.args[4]["current"]
        self.assertNotIn(FAKE_KEY, current["result"]["transcribe"])
        self.assertEqual(current["goal"], "准备英文面试 🎧 " + ai.REDACTED_CREDENTIAL)

    def test_invalid_goals_do_not_reach_the_provider(self):
        self.write_settings({"provider": "deepseek", "keyrings": {"deepseek": [FAKE_KEY]}})
        with patch.object(ai, "_completion") as completion:
            for goal in (None, [], "字" * 201, "两行\n目标", "坏字符\ud800"):
                with self.subTest(goal=goal), self.assertRaises(ai.AIError) as error:
                    ai.generate_feedback({"score": 61}, {}, goal=goal)
                self.assertEqual(error.exception.status, 400)
            completion.assert_not_called()

    def test_history_defaults_on_and_cli_can_disable_the_actual_request(self):
        self.assertTrue(ai.history_enabled())
        self.assertTrue(ai.settings_status()["history_enabled"])
        self.write_settings({"provider": "deepseek", "keyrings": {"deepseek": [FAKE_KEY]}})
        history = {"days": [{"date": "2026-12-07", "same_material": True}], "phones": [{"expected": "t"}]}
        self.assertTrue(ai.history_enabled())
        with patch("builtins.input", side_effect=["4", "0"]), redirect_stdout(StringIO()) as output:
            self.assertEqual(ai.configure(), 0)
        self.assertIn("已关闭", output.getvalue())
        self.assertFalse(ai.history_enabled())
        self.assertFalse(ai.settings_status()["history_enabled"])
        with patch.object(ai, "_completion", return_value=FEEDBACK) as completion:
            ai.generate_feedback({"score": 61}, {}, history=history)
        self.assertNotIn("history", completion.call_args.args[4])
        with patch("builtins.input", side_effect=["4", "0"]), redirect_stdout(StringIO()):
            self.assertEqual(ai.configure(), 0)
        with patch.object(ai, "_completion", return_value=FEEDBACK) as completion:
            ai.generate_feedback({"score": 61}, {}, history=history)
        self.assertEqual(completion.call_args.args[4]["history"], history)
        self.write_settings({"history_enabled": "false"})
        self.assertFalse(ai.history_enabled())


class EvidenceTests(unittest.TestCase):
    def test_complete_current_result_and_allowlisted_metadata(self):
        result = {
            "scores": {"future-score": 53.3},
            "differences": {"errors": [{"word": "vote", "phones": [{"expected": "v", "heard": "w"}]}]},
            "segments": [{"score": 57, "transcribe": "A longer answer."}],
            "reliable": False,
            "unfamiliar": [True, None, {"keep": 0}],
        }
        metadata = {"mode": "free", "prompt": "Why?", "reference": None, "schema_version": 1,
                    "engine": {"name": "OpenPronounce", "version": "1.1.0", "extra": "private"},
                    "recording_path": "private.wav", "timestamp": "2026-12-08"}
        envelope = ai._evidence(result, metadata, None, ())
        self.assertEqual(envelope, {
            "evidence_schema_version": 1,
            "current": {
                "metadata": {"mode": "free", "prompt": "Why?", "reference": None, "schema_version": 1,
                             "engine": {"name": "OpenPronounce", "version": "1.1.0"}},
                "result": result,
            },
        })

    def test_nested_keys_and_strings_are_redacted_without_losing_entries(self):
        marker = ai.REDACTED_CREDENTIAL
        result = {"segments": [{f"first:{FAKE_KEY}": "value",
                                f"first:{marker}": "keep this key",
                                "word": "do not send " + FAKE_KEY}]}
        envelope = ai._evidence(result, {"reference": FAKE_KEY}, None, (FAKE_KEY,))
        segment = envelope["current"]["result"]["segments"][0]
        self.assertNotIn(FAKE_KEY, ai._evidence_json(envelope))
        self.assertEqual(segment[f"first:{marker}"], "keep this key")
        self.assertCountEqual(segment.values(), ["value", "keep this key", "do not send " + marker])
        self.assertIn(f"first:{FAKE_KEY}", result["segments"][0])

    def test_history_drops_lowest_priority_rows_without_trimming_current(self):
        result = {"words": [{"word": "通篇", "confidence": 0.5}] * 3}
        metadata = {"mode": "read"}
        chosen = {"days": [{"date": "2026-12-08", "same_material": True}],
                  "phones": [{"expected": "r", "heard": "w", "flagged": 2}]}
        larger = {"days": [*chosen["days"], {"date": "2026-12-01", "same_material": False}],
                  "phones": [*chosen["phones"], {"expected": "l", "heard": "n", "flagged": 1}]}
        expected = ai._evidence(result, metadata, chosen, ())
        with patch.object(ai, "MAX_EVIDENCE_BYTES", len(ai._evidence_json(expected).encode("utf-8"))):
            bounded = ai._evidence(result, metadata, larger, ())
        self.assertEqual(bounded, expected)
        self.assertEqual(bounded["current"]["result"], result)
        self.assertEqual(len(larger["days"]), 2)
        self.assertEqual(len(larger["phones"]), 2)

    def test_current_result_over_budget_fails_even_without_history(self):
        with patch.object(ai, "MAX_EVIDENCE_BYTES", 128):
            with self.assertRaises(ai.AIError) as error:
                ai._evidence({"transcribe": "读" * 128}, {}, None, ())
        self.assertEqual(error.exception.status, 413)

    def test_nonfinite_structured_result_gets_actionable_error(self):
        with self.assertRaises(ai.AIError) as error:
            ai._evidence({"score": float("nan")}, {}, None, ())
        self.assertEqual(error.exception.status, 422)


class ProviderResponseTests(unittest.TestCase):
    def test_exam_guidance_applies_only_to_relevant_goals_with_enough_evidence(self):
        scores = {"accuracy": 94, "fluency": 93}
        cases = (
            ("准备英文面试", {"reliable": True, "scores": scores}, "read", False, False),
            ("IELTS Speaking 7.0", {"reliable": True, "scores": scores}, "read", True, True),
            ("雅思 7.0", {"reliable": True, "score": 96}, "read", True, False),
            ("托福 5.0", {"reliable": True, "scores": {"accuracy": 94, "fluency": True}}, "read", True, False),
            ("托福 5.0", {"reliable": False, "scores": scores}, "free", True, False),
            ("托福 5.0", {"reliable": True, "scores": scores}, "free", True, True),
        )
        for provider, message_field in (("deepseek", "messages"), ("gpt", "input")):
            spec = ai.PROVIDERS[provider]
            for goal, result, mode, has_score_rule, has_style_rule in cases:
                with self.subTest(provider=provider, goal=goal, result=result):
                    evidence = ai._evidence(result, {"mode": mode}, None, (), goal=goal)
                    _, request = ai._request_parameters(provider, spec, spec.default_model,
                                                        spec.default_effort, FAKE_KEY, evidence)
                    prompt = request[message_field][0]["content"]
                    self.assertEqual("不能把本机分数换算" in prompt, has_score_rule)
                    self.assertEqual(ai.EXAM_GOAL_GUIDANCE in prompt, has_style_rule)

    def test_registered_providers_keep_their_request_and_response_contracts(self):
        evidence = ai._evidence({"words": [{"word": "test", "start": 0.1}], "reliable": True},
                                {"mode": "free", "prompt": "What did you read?"}, None, ())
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
                self.assertEqual(ai._completion(provider, spec.default_model, spec.default_effort, FAKE_KEY, evidence),
                                 FEEDBACK)
                request = open_response.call_args.args[0]
                self.assertIn(FAKE_KEY, json.dumps(dict(request.header_items())))
                payload = json.loads(request.data)
                if spec.protocol == "gemini":
                    self.assertTrue(request.full_url.endswith(f"/{spec.default_model}:generateContent"))
                    item = payload["contents"][0]["parts"][0]["text"]
                else:
                    self.assertEqual(payload["model"], spec.default_model)
                    messages = payload["input"] if spec.protocol == "responses" else payload["messages"]
                    item = messages[-1]["content"]
                self.assertEqual(json.loads(item), evidence)

    def test_deep_provider_json_is_reported_without_dropping_the_request(self):
        with patch.object(ai, "build_opener") as build:
            body = b"[" * 1500 + b"0" + b"]" * 1500
            build.return_value.open.return_value = BytesIO(body)
            with self.assertRaises(ai.AIError) as error:
                ai._completion("deepseek", "deepseek-flash", "none", FAKE_KEY, {})
        self.assertEqual(error.exception.status, 502)


if __name__ == "__main__":
    unittest.main()
