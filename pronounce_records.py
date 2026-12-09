"""Store practice records in folders and make downloadable ZIPs on demand."""

import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


PRACTICE_ID = r"[0-9]{8}-[0-9]{6}-(?:[0-9]{6}|[0-9a-f]{8})"
EVIDENCE_FILES = ("metadata.json", "result.json")
RECORD_FILES = (*EVIDENCE_FILES, "report.md", "recording.wav")
FEEDBACK_FILE = re.compile(r"feedback/([a-z][a-z0-9-]*)\.json")
MAX_FEEDBACK_BYTES = 2_097_152
SCHEMA_VERSION = 1


def _entry(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _regular(path, kind):
    entry = _entry(path)
    if (entry is None or not kind(entry.st_mode)
            or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    return entry


def _require(path, kind):
    entry = _regular(path, kind)
    if entry is None:
        raise FileNotFoundError(path)
    return entry


def _identity(entry):
    return (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns) if entry is not None else None


def _directory_identity(path):
    entry = _require(path, stat.S_ISDIR)
    return entry.st_dev, entry.st_ino


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _read_limited(stream, limit, message):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(message)
    return data


def _feedback_document(data, provider):
    document = json.loads(data)
    models = document.get("models") if isinstance(document, dict) else None
    if not isinstance(models, dict) or document.get("provider") != provider:
        raise ValueError("已保存的 AI 评价格式无效。")
    for model, review in models.items():
        if (not isinstance(review, dict) or model != review.get("model")
                or not isinstance(review.get("feedback"), str)
                or not isinstance(review.get("next_task"), dict)):
            raise ValueError("已保存的 AI 评价格式无效。")
    return document


class RecordStore:
    def __init__(self, root, *, providers):
        self.root = Path(root)
        self._providers = frozenset(providers)

    def ensure_root(self):
        self.root.mkdir(exist_ok=True)
        _require(self.root, stat.S_ISDIR)
        return self.root

    def save(self, wav_bytes, summary, result, save_wav, *, source_text="", topic=""):
        report = "# OpenPronounce 英语口语评估\n\n" + "\n".join(f"    {line}" for line in summary.splitlines())
        result_json = _json_text(result)
        try:
            engine_version = version("openpronounce")
        except PackageNotFoundError:
            engine_version = None

        self.ensure_root()
        with TemporaryDirectory(prefix=".saving-", dir=self.root) as temp:
            staging = Path(temp)
            (staging / "report.md").write_text(report + "\n", encoding="utf-8", newline="\n")
            (staging / "result.json").write_text(result_json, encoding="utf-8", newline="\n")
            (staging / "feedback").mkdir()
            if save_wav:
                (staging / "recording.wav").write_bytes(wav_bytes)

            timestamp = datetime.now().astimezone()
            while True:
                practice_id = f"{timestamp:%Y%m%d-%H%M%S-%f}"
                destination = self.root / practice_id
                if _entry(destination) is None:
                    metadata = {
                        "id": practice_id,
                        "timestamp": timestamp.isoformat(),
                        "mode": "read" if source_text else "free",
                        "reference": source_text or None,
                        "prompt": topic or None,
                        "schema_version": SCHEMA_VERSION,
                        "engine": {"name": "OpenPronounce", "version": engine_version},
                    }
                    (staging / "metadata.json").write_text(_json_text(metadata), encoding="utf-8", newline="\n")
                    try:
                        staging.rename(destination)
                    except FileExistsError:
                        pass
                    else:
                        return practice_id
                timestamp += timedelta(microseconds=1)

    def path(self, practice_id):
        if not isinstance(practice_id, str) or not re.fullmatch(PRACTICE_ID, practice_id):
            raise FileNotFoundError("Invalid practice ID")
        _require(self.root, stat.S_ISDIR)
        folder = self.root / practice_id
        _require(folder, stat.S_ISDIR)
        for name in EVIDENCE_FILES:
            _require(folder / name, stat.S_ISREG)
        return folder

    def _folders(self):
        if not _regular(self.root, stat.S_ISDIR):
            return
        for folder in sorted(self.root.iterdir(), reverse=True):
            if (re.fullmatch(PRACTICE_ID, folder.name) and _regular(folder, stat.S_ISDIR)
                    and all(_regular(folder / name, stat.S_ISREG) for name in EVIDENCE_FILES)):
                yield folder

    def ids(self):
        return [folder.name for folder in self._folders()]

    def list(self):
        return [
            {"id": folder.name, "filename": folder.name,
             "has_wav": _regular(folder / "recording.wav", stat.S_ISREG) is not None, "kind": "folder"}
            for folder in self._folders()
        ]

    @contextmanager
    def _open_member(self, folder, name):
        directories = [self.root, folder]
        if name not in RECORD_FILES:
            if not FEEDBACK_FILE.fullmatch(name):
                raise FileNotFoundError(name)
            directories.append(folder / "feedback")
        container_ids = [_directory_identity(directory) for directory in directories]
        path = folder / name
        expected = _identity(_require(path, stat.S_ISREG))
        with path.open("rb") as stream:
            if (_identity(os.fstat(stream.fileno())) != expected
                    or [_directory_identity(directory) for directory in directories] != container_ids):
                raise ValueError("练习文件在打开期间发生变化。")
            yield stream
            if _identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("练习文件在读取期间发生变化。")

    def read(self, practice_id, name):
        with self._open_member(self.path(practice_id), name) as stream:
            return stream.read()

    def export(self, practice_id, output):
        path = self.path(practice_id)
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            for name in RECORD_FILES:
                try:
                    with self._open_member(path, name) as source, archive.open(name, "w") as target:
                        copyfileobj(source, target)
                except FileNotFoundError:
                    if name in EVIDENCE_FILES:
                        raise

            directory = path / "feedback"
            if not _regular(directory, stat.S_ISDIR):
                return
            for candidate in sorted(directory.iterdir()):
                name = f"feedback/{candidate.name}"
                match = FEEDBACK_FILE.fullmatch(name)
                if not match:
                    continue
                try:
                    with self._open_member(path, name) as stream:
                        data = _read_limited(stream, MAX_FEEDBACK_BYTES, "保存的 AI 评价太大。")
                    _feedback_document(data, match[1])
                except (FileNotFoundError, ValueError, RecursionError):
                    # Keep unrelated or broken files out of the exported record.
                    continue
                archive.writestr(name, data)

    def _revision(self, path):
        entry = _require(path, stat.S_ISDIR)
        return (entry.st_dev, entry.st_ino,
                *(_identity(_require(path / name, stat.S_ISREG)) for name in EVIDENCE_FILES))

    def read_evidence(self, practice_id):
        path = self.path(practice_id)
        revision = self._revision(path)
        with self._open_member(path, "metadata.json") as stream:
            metadata = json.loads(_read_limited(stream, 16_384, "练习元数据太大。"))
        with self._open_member(path, "result.json") as stream:
            result = json.loads(_read_limited(stream, 2_097_152, "评估数据太大。请重新录制较短的内容。"))
        if not isinstance(metadata, dict) or metadata.get("id") != practice_id or not isinstance(result, dict):
            raise ValueError("练习元数据或评估结果格式无效。")
        if self._revision(path) != revision:
            raise ValueError("练习内容在读取期间发生变化。")
        return metadata, result, revision

    def read_summary_record(self, practice_id):
        metadata, result, _ = self.read_evidence(practice_id)
        return metadata, result

    def save_feedback(self, practice_id, revision, feedback):
        path = self.path(practice_id)
        if self._revision(path) != revision:
            raise ValueError("练习内容在评价期间发生变化。")
        provider = feedback["provider"]
        name = f"feedback/{provider}.json"
        if provider not in self._providers or not FEEDBACK_FILE.fullmatch(name):
            raise ValueError("不支持保存此 AI 的评价。")
        model = feedback["model"]
        directory = path / "feedback"
        directory.mkdir(exist_ok=True)
        _require(directory, stat.S_ISDIR)
        destination = path / name
        document = {"provider": provider, "models": {}}
        old = _entry(destination)
        if old is not None:
            with self._open_member(path, name) as stream:
                document = _feedback_document(_read_limited(stream, MAX_FEEDBACK_BYTES, "保存的 AI 评价太大。"), provider)
        document["models"][model] = {
            "model": model,
            "model_label": feedback["model_label"],
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "effort": feedback.get("effort"),
            "feedback": feedback["feedback"],
            "next_task": feedback["next_task"],
        }
        contents = _json_text(document).encode("utf-8")
        if len(contents) > MAX_FEEDBACK_BYTES:
            raise ValueError("这份练习的 AI 评价太大。")
        temporary = NamedTemporaryFile(dir=directory, prefix=".saving-", suffix=".tmp", delete=False)
        staging = Path(temporary.name)
        try:
            with temporary:
                temporary.write(contents)
            _require(directory, stat.S_ISDIR)
            if self._revision(path) != revision or _identity(_entry(destination)) != _identity(old):
                raise ValueError("练习内容在保存期间发生变化。")
            staging.replace(destination)
        finally:
            staging.unlink(missing_ok=True)
        return name
