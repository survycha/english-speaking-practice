import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pronounce_history import PHONE_FILE, PROGRESS_FILE, history_context, refresh_progress
from pronounce_records import RecordStore


def word(expected="θ", heard="s", *, flagged=True, **fields):
    return {"word": "PRIVATE WORD", "mispronounced": flagged,
            "phones": [{"expected": expected, "heard": heard, "start": 0.1, "end": 0.3}], **fields}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RecordStore(Path(temp.name) / "records", providers=())
        self.root = self.store.ensure_root()
        self.number = 0

    def record(self, day, *, minute=0, mode="read", material="Private reference", score=80,
               reliable=True, version="1.1.0", words=()):
        self.number += 1
        clock = f"12{minute:02d}00"
        identity = f"{day.replace('-', '')}-{clock}-{self.number:06d}"
        metadata = {
            "id": identity, "timestamp": f"{day}T12:{minute:02d}:00.{self.number:06d}+08:00",
            "mode": mode, "engine": {"name": "OpenPronounce", "version": version},
            "reference": material if mode == "read" else None,
            "prompt": material if mode == "free" else None,
        }
        result = {"scores": {"total": score}, "reliable": reliable,
                  "transcribe": "PRIVATE TRANSCRIPT", "differences": {"words": list(words)}}
        folder = self.root / identity
        folder.mkdir()
        (folder / "report.md").write_text("PRIVATE REPORT", encoding="utf-8")
        (folder / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return identity, metadata, result

    def test_history_prioritizes_same_material_and_caps_distinct_local_dates(self):
        same_topic = self.record("2026-12-12", score=84, material="PRIVATE   REFERENCE")
        self.record("2026-12-12", minute=1, material="Later different text", score=99)
        self.record("2026-12-01", score=70)
        for day in range(3, 9):
            self.record(f"2026-12-{day:02d}", material="Unrelated")
        self.record("2026-11-30")
        self.record("2026-12-13", mode="free")
        self.record("2026-12-13", version="1.0.0")
        self.record("2026-12-13", reliable=False)
        self.record("2026-12-14", minute=1)
        missing_id, _, _ = self.record("2026-12-13")
        (self.root / missing_id / "result.json").unlink()
        current_id, metadata, result = self.record("2026-12-14")

        history = history_context(self.store, current_id, metadata, result)
        self.assertEqual([row["date"] for row in history["days"]],
                         ["2026-12-12", "2026-12-01", "2026-12-08", "2026-12-07", "2026-12-06"])
        self.assertEqual(history["days"][0], {"date": "2026-12-12", "same_material": True,
                                             "sample_count": 2, "scores": {"total": 84}})
        context_json = json.dumps(history)
        for secret in ("Private reference", "PRIVATE", "Later different text", same_topic[0]):
            self.assertNotIn(secret, context_json)

    def test_phone_context_uses_complete_aligned_word_data_and_recurrence(self):
        observed = [word(), word("θ", "θ", flagged=False), word("θ", "θ")]
        self.record("2026-12-10", words=[*observed, word(guessed=True), word(missing=True)])
        self.record("2026-12-11", words=[*observed, word("ð", "d"), word("æ", "ə")])
        # One long batch on the same day does not qualify for cross-day recurrence.
        self.record("2026-12-12", words=[word("f", "v")] * 7)
        identifier, metadata, result = self.record("2026-12-14")
        expected = [{"expected": "θ", "heard": "s", "flagged": 2, "opportunities": 6, "days": 2}]
        self.assertEqual(history_context(self.store, identifier, metadata)["phones"], expected)
        self.assertEqual(history_context(self.store, identifier, metadata, {**result, "reliable": False})["phones"], [])

        self.record("2026-12-10", mode="free", words=observed)
        self.record("2026-12-11", mode="free", words=observed)
        free, metadata, result = self.record("2026-12-14", mode="free")
        self.assertEqual(history_context(self.store, free, metadata, result)["phones"], [])

    def test_progress_rebuild_disjoins_modes_and_versions_and_reads_no_reports(self):
        first, _, _ = self.record("2026-12-10", score=70, words=[word()])
        self.record("2026-12-10", score=90, words=[word("θ", "θ")])
        self.record("2026-12-10", score=34, reliable=False)
        self.record("2026-12-10", score=67, mode="free")
        self.record("2026-12-11", score=91, version="1.0.0", words=[word("ð", "d")])
        self.record("2026-12-11", score=92, words=[word()])
        source = refresh_progress(self.store)
        self.assertEqual((self.root / PROGRESS_FILE).read_bytes(), source)
        html = source.decode("utf-8")
        self.assertIn("朗读模式", html)
        self.assertIn("自由模式", html)
        self.assertIn("朗读组 1 · 2 天", html)
        self.assertIn("80.0", html)
        self.assertIn("<meter min='0' max='100' value='80.0'", html)
        self.assertIn("评分引擎 1.0.0", html)
        self.assertNotIn("34.0", html)
        self.assertNotIn("PRIVATE", html)
        self.assertNotIn("Private reference", html)
        self.assertNotIn("https://", html)
        payload = json.loads((self.root / PHONE_FILE).read_bytes())
        self.assertEqual(payload["engines"][1]["phones"], [
            {"expected": "θ", "opportunities": 3, "suspected_substitutions": [
                {"heard": "s", "flagged": 2, "days": 2},
            ]},
        ])
        # Moving report outside the visible tree simulates a record leaving the live set.
        self.store.path(first).rename(self.root / ".recycled")
        refresh_progress(self.store)
        payload = json.loads((self.root / PHONE_FILE).read_bytes())
        self.assertEqual(payload["engines"][1]["phones"][0]["opportunities"], 2)
        self.assertEqual(list(self.root.glob(".progress-*.tmp")), [])

    def test_empty_progress_creates_both_local_files(self):
        html = refresh_progress(self.store).decode("utf-8")
        self.assertIn("还没有可用的评分记录", html)
        self.assertEqual(json.loads((self.root / PHONE_FILE).read_bytes())["engines"], [])


if __name__ == "__main__":
    unittest.main()
