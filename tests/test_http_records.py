from contextlib import closing
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import urlencode
from unittest.mock import patch
import wave
from zipfile import ZipFile

import pronounce_app as app
from pronounce_records import RecordStore


class RecordHttpTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        temp = Path(temporary.name)
        root = temp / "口语练习记录"
        self.records = RecordStore(root, providers=app.PROVIDERS)
        updates = patch.multiple(app, RECORDS=self.records, RECORDINGS_DIR=root, CONFIG_FILE=temp / "config.json")
        updates.start()
        self.addCleanup(updates.stop)
        self.server = app.RecorderServer(("127.0.0.1", 0), app.RecorderHandler)
        self.addCleanup(self.server.server_close)
        worker = Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, data=None, *, content_type="application/json", local=True):
        headers = {"Content-Type": content_type}
        if local:
            headers["X-Pronounce-Request"] = "1"
        if isinstance(data, dict):
            data = json.dumps(data)
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as connection:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()

    def test_folder_round_trip_with_feedback_and_zip_download(self):
        audio = BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(32_000))
        query = urlencode({"mode": "free", "topic": "What makes you happy?", "save_wav": "1"})
        current = {"reliable": True, "score": 83, "words": [{"word": "practice", "confidence": 0.95}]}
        with patch.object(app, "assess_audio", return_value=current) as engine:
            status, _, body = self.request("POST", f"/api/v2/assess?{query}", audio.getvalue(),
                                           content_type="audio/wav")
        self.assertEqual(status, 200)
        self.assertEqual(engine.call_args.args[1], "")
        practice_id = json.loads(body)["id"]
        entries = json.loads(self.request("GET", "/practices")[2])["items"]
        self.assertEqual([item["id"] for item in entries], [practice_id])

        provider_feedback = {"provider": "deepseek", "model": "deepseek-flash", "model_label": "DeepSeek Flash",
                             "feedback": "模拟评价", "next_task": {"type": "question", "text": "What next?"}}
        report = self.records.path(practice_id) / "report.md"
        report.write_text("DISPLAY_ONLY_DO_NOT_SEND", encoding="utf-8")
        history = {"days": [{"date": "2026-12-08", "scores": {"total": 74}}], "phones": []}
        with patch.object(app, "generate_feedback", return_value=provider_feedback) as coach, \
                patch.object(app, "history_enabled", return_value=True), \
                patch.object(app, "history_context", return_value=history):
            status, _, body = self.request("POST", "/api/ai/evaluate",
                                           {"id": practice_id, "goal": "准备英文面试"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["feedback_file"], "feedback/deepseek.json")
        self.assertEqual(coach.call_args.args[0], current)
        self.assertEqual(coach.call_args.args[1]["prompt"], "What makes you happy?")
        self.assertEqual(coach.call_args.kwargs["history"], history)
        self.assertEqual(coach.call_args.kwargs["goal"], "准备英文面试")
        self.assertNotIn("DISPLAY_ONLY_DO_NOT_SEND", repr(coach.call_args))

        status, headers, body = self.request("GET", f"/practice/{practice_id}/archive.zip")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Disposition"], f'attachment; filename="{practice_id}.zip"')
        self.assertEqual(int(headers["Content-Length"]), len(body))
        with ZipFile(BytesIO(body)) as download:
            self.assertEqual(set(download.namelist()),
                             {"metadata.json", "result.json", "report.md", "recording.wav", "feedback/deepseek.json"})
            self.assertEqual(json.loads(download.read("metadata.json"))["prompt"], "What makes you happy?")
            self.assertEqual(download.read("recording.wav"), audio.getvalue())
        self.assertEqual(list(self.records.root.glob("*.zip")), [])
        self.assertEqual(self.request("DELETE", f"/practice/{practice_id}/archive.zip", local=False)[0], 403)
        status, headers, page = self.request("GET", "/api/history/progress")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(page, (self.records.root / "练习进步.html").read_bytes())
        self.assertTrue((self.records.root / "音素统计.json").is_file())
        self.assertNotIn(b"What makes you happy?", page)

    def test_history_disabled_does_not_scan_and_display_file_is_optional(self):
        practice_id = self.records.save(b"", "Display report", {"score": 83}, False, source_text="Original")
        (self.records.path(practice_id) / "report.md").unlink()
        feedback = {"provider": "deepseek", "model": "deepseek-flash", "model_label": "DeepSeek Flash",
                    "feedback": "模拟评价", "next_task": {"type": "question", "text": "What next?"}}
        with patch.object(app, "history_enabled", return_value=False), \
                patch.object(app, "history_context") as history, \
                patch.object(app, "generate_feedback", return_value=feedback) as coach:
            status, _, data = self.request("POST", "/api/ai/evaluate", {"id": practice_id})
        self.assertEqual(status, 200)
        self.assertIn("feedback_file", json.loads(data))
        self.assertIsNone(coach.call_args.kwargs["history"])
        self.assertEqual(coach.call_args.kwargs["goal"], "")
        history.assert_not_called()
        self.assertEqual(self.request("GET", f"/practice/{practice_id}/report.md")[0], 404)
        self.assertEqual(self.request("GET", f"/practice/{practice_id}/archive.zip")[0], 200)

    def test_deleting_record_refreshes_local_progress(self):
        practice_id = self.records.save(b"", "Display", {"reliable": True, "score": 83},
                                        False, source_text="Read this.")
        status, _, before = self.request("GET", "/api/history/progress")
        self.assertEqual(status, 200)
        self.assertIn(b"value='83.0'", before)
        removed = self.records.root / ".recycled-test"
        with patch("pronounce_recycle.recycle_record", side_effect=lambda folder: folder.rename(removed)):
            self.assertEqual(self.request("DELETE", f"/practice/{practice_id}/archive.zip")[0], 200)
        after = (self.records.root / "练习进步.html").read_bytes()
        self.assertNotIn(b"value='83.0'", after)
        self.assertTrue(removed.is_dir())

    def test_zip_only_id_is_not_read_or_deleted(self):
        self.records.root.mkdir()
        practice_id = "20260101-090000-000001"
        legacy = self.records.root / f"{practice_id}.zip"
        with ZipFile(legacy, "w") as archive:
            archive.writestr("report.md", "Existing archive")
        before = legacy.read_bytes()
        self.assertEqual(json.loads(self.request("GET", "/practices")[2])["items"], [])
        self.assertEqual(self.request("GET", f"/practice/{practice_id}/archive.zip")[0], 404)
        self.assertEqual(self.request("DELETE", f"/practice/{practice_id}/archive.zip")[0], 404)
        self.assertEqual(legacy.read_bytes(), before)

    def test_export_can_spool_a_larger_record(self):
        audio = Random(42).randbytes(2 * 1024 * 1024 + 1024)
        practice_id = self.records.save(audio, "Large recording fixture", {"score": 82}, True)
        status, headers, body = self.request("GET", f"/practice/{practice_id}/archive.zip")
        self.assertEqual(status, 200)
        self.assertGreater(int(headers["Content-Length"]), 2 * 1024 * 1024)
        with ZipFile(BytesIO(body)) as download:
            self.assertEqual(download.read("recording.wav"), audio)
        self.assertEqual(list(self.records.root.glob("*.zip")), [])
