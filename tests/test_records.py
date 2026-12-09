import unittest
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
from tempfile import SpooledTemporaryFile, TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from pronounce_records import RecordStore


def feedback(provider="deepseek", model="flash", text="Use a shorter pause."):
    return {
        "provider": provider, "model": model, "model_label": model.capitalize(),
        "effort": "low", "feedback": text,
        "next_task": {"type": "question", "text": "What did you do today?"},
    }


class RecordStoreTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "records"
        self.store = RecordStore(self.root, providers=("deepseek", "gpt"))

    def test_save_publishes_complete_folders_with_mode_and_optional_wav(self):
        reading = self.store.save(b"recording", "Report", {"score": 75}, True, source_text="We will read.")
        speaking = self.store.save(b"unused", "Report", {}, False, topic="What do you want to read?")

        metadata = json.loads(self.store.read(reading, "metadata.json"))
        self.assertEqual((metadata["id"], metadata["mode"], metadata["reference"]), (reading, "read", "We will read."))
        self.assertIsNotNone(datetime.fromisoformat(metadata["timestamp"]).utcoffset())
        self.assertEqual(json.loads(self.store.read(reading, "result.json")), {"score": 75})
        self.assertEqual(self.store.read(reading, "recording.wav"), b"recording")

        metadata = json.loads(self.store.read(speaking, "metadata.json"))
        self.assertEqual((metadata["mode"], metadata["prompt"]), ("free", "What do you want to read?"))
        with self.assertRaises(FileNotFoundError):
            self.store.read(speaking, "recording.wav")
        self.assertEqual({item["id"]: item["has_wav"] for item in self.store.list()}, {reading: True, speaking: False})
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_failed_publish_and_feedback_replacement_leave_no_staging_files(self):
        with patch.object(Path, "rename", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.save(b"", "Report", {}, False)
        self.assertEqual(list(self.root.iterdir()), [])

        practice = self.store.save(b"", "Report", {}, False)
        _, _, revision = self.store.read_evidence(practice)
        name = self.store.save_feedback(practice, revision, feedback())
        existing = self.store.read(practice, name)
        with patch.object(Path, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.save_feedback(practice, revision, feedback(text="Replacement"))
        self.assertEqual(self.store.read(practice, name), existing)
        self.assertEqual([item.name for item in (self.root / practice / "feedback").iterdir()], ["deepseek.json"])

    def test_repeated_model_feedback_preserves_other_models_and_checks_evidence_revision(self):
        practice = self.store.save(b"", "Report", {}, False)
        _, _, revision = self.store.read_evidence(practice)
        name = self.store.save_feedback(practice, revision, feedback())
        self.store.save_feedback(practice, revision, feedback(model="pro"))
        self.store.save_feedback(practice, revision, feedback(text="Replacement"))
        models = json.loads(self.store.read(practice, name))["models"]
        self.assertEqual(set(models), {"flash", "pro"})
        self.assertEqual(models["flash"]["feedback"], "Replacement")
        self.assertEqual(models["pro"]["feedback"], "Use a shorter pause.")

        (self.root / practice / "report.md").write_text("Changed report", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.save_feedback(practice, revision, feedback())

    def test_zip_stream_preserves_feedback_from_a_removed_provider(self):
        historic = RecordStore(self.root, providers=("retired",))
        practice = historic.save(b"saved audio", "Report", {}, True)
        _, _, revision = historic.read_evidence(practice)
        name = historic.save_feedback(practice, revision, feedback(provider="retired"))
        folder = self.root / practice
        (folder / "feedback" / "unrelated.json").write_text('{"password":"ignored"}', encoding="utf-8")
        (folder / "feedback" / "gpt.json").write_text(
            '{"provider":"gpt","models":{"gpt-key":"not a review"}}', encoding="utf-8")
        (folder / "extra.txt").write_text("Excluded", encoding="utf-8")

        with SpooledTemporaryFile(max_size=64, mode="w+b") as output:
            self.store.export(practice, output)
            self.assertFalse(output.closed)
            self.assertGreater(output.tell(), 64)
            output.seek(0)
            with ZipFile(BytesIO(output.read())) as archive:
                self.assertEqual(set(archive.namelist()), {
                    "metadata.json", "result.json", "report.md", "recording.wav", name,
                })
                self.assertEqual(archive.read(name), historic.read(practice, name))
                self.assertEqual(archive.read("recording.wav"), b"saved audio")
        self.assertEqual(list(self.root.glob("*.zip")), [])

    def test_archive_file_and_partial_folder_are_not_listed(self):
        practice = self.store.save(b"", "Report", {}, False)
        (self.root / f"{practice}.zip").write_bytes(b"unused old ZIP")
        (self.root / "20261209-170105-000000").mkdir()
        self.assertEqual(self.store.ids(), [practice])
        with self.assertRaises(FileNotFoundError):
            self.store.read(practice, "../result.json")

    def test_open_detects_file_replaced_between_validation_and_read(self):
        practice = self.store.save(b"", "Report", {}, False)
        report = self.root / practice / "report.md"
        unexpected = self.root / "unexpected.md"
        unexpected.write_bytes(report.read_bytes())
        real_open = Path.open

        def intercepted(path, *args, **kwargs):
            return real_open(unexpected if path == report else path, *args, **kwargs)

        with patch.object(Path, "open", intercepted):
            with self.assertRaises(ValueError):
                self.store.read(practice, "report.md")


if __name__ == "__main__":
    unittest.main()
