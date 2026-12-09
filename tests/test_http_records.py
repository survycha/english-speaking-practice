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
        with patch.object(app, "assess_audio", return_value={"reliable": True, "score": 83}) as engine:
            status, _, body = self.request("POST", f"/api/v2/assess?{query}", audio.getvalue(),
                                           content_type="audio/wav")
        self.assertEqual(status, 200)
        self.assertEqual(engine.call_args.args[1], "")
        practice_id = json.loads(body)["id"]
        entries = json.loads(self.request("GET", "/practices")[2])["items"]
        self.assertEqual([item["id"] for item in entries], [practice_id])

        provider_feedback = {"provider": "deepseek", "model": "deepseek-flash", "model_label": "DeepSeek Flash",
                             "feedback": "模拟评价", "next_task": {"type": "question", "text": "What next?"}}
        with patch.object(app, "generate_feedback", return_value=provider_feedback):
            status, _, body = self.request("POST", "/api/ai/evaluate", {"id": practice_id})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["feedback_file"], "feedback/deepseek.json")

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
