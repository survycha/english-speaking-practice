"""A loopback-only English pronunciation recorder for OpenPronounce 1.1."""

import argparse
from contextlib import closing, suppress
from copy import copy
from datetime import date, datetime, timedelta
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
from shutil import copyfileobj
import socket
import sys
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
from time import sleep
import traceback
from urllib.parse import parse_qs, urlsplit
import wave
import webbrowser
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from zlib import error as CompressionError

from pronounce_ai import AIError, EFFORTS, generate_feedback, select_provider, settings_status
from pronounce_console import can_control_console, set_console_hidden
from pronounce_lock import open_hidden_lock
from pronounce_session import PageSessions


APP_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = APP_DIR / "口语练习记录"
CONFIG_FILE = APP_DIR / "config.json"
LEGACY_PRACTICE_DAYS_FILE = APP_DIR / "practice_days.json"
INSTANCE_KEY = sha256(os.path.normcase(str(APP_DIR)).encode("utf-8")).hexdigest()
SAMPLE_RATE = 16_000
MAX_SECONDS = 120
MAX_BYTES = MAX_SECONDS * SAMPLE_RATE * 2 + 1024
PRACTICE_ID = r"[0-9]{8}-[0-9]{6}-(?:[0-9]{6}|[0-9a-f]{8})"
DOWNLOAD_PATH = re.compile(rf"/practice/({PRACTICE_ID})/(archive\.zip|report\.md|recording\.wav)")
OPEN_PATH = re.compile(rf"/practice/({PRACTICE_ID})/open")
AVATAR_PATH = re.compile(r"/avatars/([a-z0-9-]+\.(?:png|jpg|webp))")
AVATAR_TYPES = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg"}
ASSESSMENT_DEFAULTS = {"/api/v2/assess": None, "/assess": "1", "/assess/report-only": "0"}
ASSESSMENT_LOCK = Lock()
AI_LOCK = Lock()
ARCHIVE_LOCK = Lock()
CONFIG_LOCK = Lock()
QUALITY_REASONS = {
    "recording too short": "有效录音太短",
    "recording silent": "几乎没有录到声音",
    "recording too quiet": "录音音量过低",
    "recording clipped": "录音音量过高，出现削波",
    "recording noisy": "录音背景噪声较大",
    "the recording does not match the sentence": "录音与朗读文本不匹配",
    "speech that is not in the sentence": "录音中的部分内容超出朗读文本",
    "less than 3 s of speech": "有效讲话不足 3 秒",
    "fewer than 4 words recognized": "模型识别到的词少于 4 个",
}


def read_pcm(wav_bytes):
    with wave.open(BytesIO(wav_bytes), "rb") as recording:
        if (recording.getnchannels(), recording.getframerate(), recording.getsampwidth()) != (1, SAMPLE_RATE, 2):
            raise ValueError("录音格式应为 16 kHz 单声道 16 位 WAV。请重新录音。")
        frames = recording.getnframes()
        duration = frames / SAMPLE_RATE
        if not 0.6 <= duration <= MAX_SECONDS:
            raise ValueError("请录制 0.6 到 120 秒的音频。")
        pcm = recording.readframes(frames)
        if len(pcm) != frames * 2:
            raise ValueError("录音数据不完整。请重新录音。")
    return pcm, duration


def assess_audio(pcm, source_text):
    import numpy as np
    from openpronounce import assess

    waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if source_text:
        # The trained scores and phone feedback are available with one model.
        return assess(waveform, source_text, lang="en", acoustic=False, transcription=False, prosody=False)
    return assess(waveform, lang="en")


def ipa(value):
    if isinstance(value, (list, tuple)):
        value = "".join(value)
    return f"/{value}/" if value else "—"


def time_span(item):
    start, end = item.get("start"), item.get("end")
    return f"（{start:.2f}–{end:.2f} 秒）" if start is not None and end is not None else ""


def make_summary(result, source_text, duration, topic=""):
    mode = "按原文朗读" if source_text else "自由口述"
    lines = [f"{mode} · 英语 · 录音 {duration:.1f} 秒"]
    if source_text:
        lines.append(f"朗读原文：{source_text}")
    elif topic:
        lines.append(f"口语题目：{topic}")
    if result.get("transcribe"):
        lines.append(f"机器转写：{result['transcribe']}")
    speech_duration = result.get("speech_duration")
    if isinstance(speech_duration, (int, float)):
        lines.append(f"检测到的讲话时长：{speech_duration:.1f} 秒")

    quality = result.get("audio_quality") or {}
    metrics = (
        ("level_db", "输入电平 {:.1f} dBFS"),
        ("snr_db", "估算信噪比 {:.1f} dB"),
        ("clipping_ratio", "削波比例 {:.2%}"),
    )
    quality_details = [label.format(quality[key]) for key, label in metrics
                       if isinstance(quality.get(key), (int, float))]
    if quality_details:
        lines.append("录音质量：" + " · ".join(quality_details))

    lines.append("")
    if result.get("reliable") is False:
        lines.append("这次评分可靠性较低，建议根据提示重录。")
        for reason in result.get("reasons", []):
            translated = QUALITY_REASONS.get(reason, reason)
            if reason.startswith("not said: "):
                translated = f"模型可能没有听到 {reason.removeprefix('not said: ')}"
            lines.append(f"• {translated}")
    else:
        scores = result.get("scores") or {}
        dimensions = {"total": "总分", "accuracy": "发音准确度", "fluency": "流利度", "prosodic": "韵律"}
        values = {"total": result.get("score"), **scores}
        numbers = [f"{label} {values[key]:.1f}/100" for key, label in dimensions.items()
                   if isinstance(values.get(key), (int, float))]
        lines.append(" · ".join(numbers) if numbers else "模型未能给出可用分数。")

    if source_text:
        differences = result.get("differences") or {}
        spans = {word.get("position"): word for word in differences.get("words", [])}
        words = differences.get("errors", [])
        title = "模型标记的词（建议结合原音核对）"
    else:
        words = [word for word in result.get("words", []) if word.get("unclear")]
        spans = {}
        title = "模型听得不清楚的词（建议结合原音核对）"

    if words:
        lines.extend(["", title])
        for word in words:
            timing = time_span(spans.get(word.get("position"), word))
            if word.get("missing"):
                detail = "模型可能漏听了这个词"
            else:
                expected = ipa(word.get("expected"))
                heard = ipa(word.get("actual") or word.get("heard"))
                detail = f"参考音 {expected}，模型听到 {heard}"
            lines.append(f"• {word.get('word', '—')}{timing}：{detail}")
            if not word.get("missing"):
                for phone in word.get("phones", []):
                    expected, heard = phone.get("expected"), phone.get("heard")
                    if expected and expected != heard:
                        heard_label = f"听到 {ipa(heard)}" if heard else "模型未听到该音"
                        lines.append(f"  · 音素{time_span(phone)}：参考 {ipa(expected)}，{heard_label}")
    elif result.get("reliable") is True:
        lines.extend(["", "本次模型未标记需要复听的词。"])

    return "\n".join(lines)


def save_practice(wav_bytes, summary, result, save_wav):
    RECORDINGS_DIR.mkdir(exist_ok=True)
    report = "# OpenPronounce 英语口语评估\n\n" + "\n".join(f"    {line}" for line in summary.splitlines())
    result_json = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    # Stage in the destination directory so the ZIP inherits its Windows file permissions.
    temporary = NamedTemporaryFile(prefix=".saving-", suffix=".tmp", dir=RECORDINGS_DIR, delete=False)
    staging = Path(temporary.name)
    try:
        with temporary, ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("report.md", report + "\n")
            archive.writestr("result.json", result_json + "\n")
            if save_wav:
                archive.writestr("recording.wav", wav_bytes)

        timestamp = datetime.now()
        while True:
            practice_id = f"{timestamp:%Y%m%d-%H%M%S-%f}"
            destination = RECORDINGS_DIR / f"{practice_id}.zip"
            try:
                staging.rename(destination)
            except FileExistsError:
                timestamp += timedelta(microseconds=1)
            else:
                return practice_id
    finally:
        staging.unlink(missing_ok=True)


def list_practices():
    items = []
    for archive in sorted(RECORDINGS_DIR.glob("*.zip"), reverse=True):
        if not re.fullmatch(PRACTICE_ID, archive.stem) or archive.is_symlink() or not archive.is_file():
            continue
        try:
            with ARCHIVE_LOCK, ZipFile(archive) as package:
                has_wav = "recording.wav" in package.namelist()
        except FileNotFoundError:
            continue
        except (BadZipFile, OSError):
            has_wav = None
        items.append({"id": archive.stem, "filename": archive.name, "has_wav": has_wav})
    return items


def practice_date(practice_id):
    try:
        return datetime.strptime(practice_id[:8], "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def valid_days(values):
    days = set()
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str):
                with suppress(ValueError):
                    days.add(date.fromisoformat(value).isoformat())
    return days


def read_config():
    try:
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("config.json must contain a JSON object")
    config["hide_background"] = config.get("hide_background") is True
    config["practice_days"] = sorted(valid_days(config.get("practice_days")))
    return config


def save_config(config):
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=CONFIG_FILE.parent,
                                    prefix=".config-", suffix=".tmp", delete=False)
    staging = Path(temporary.name)
    try:
        with temporary:
            json.dump(config, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        staging.replace(CONFIG_FILE)
    finally:
        staging.unlink(missing_ok=True)


def initialize_config():
    with CONFIG_LOCK:
        config = read_config()
        if LEGACY_PRACTICE_DAYS_FILE.exists():
            old_days = json.loads(LEGACY_PRACTICE_DAYS_FILE.read_text(encoding="utf-8-sig"))
            if not isinstance(old_days, list):
                raise ValueError("practice_days.json must contain a JSON list")
            config["practice_days"] = sorted(set(config["practice_days"]) | valid_days(old_days))
            save_config(config)
            LEGACY_PRACTICE_DAYS_FILE.unlink()
        elif not CONFIG_FILE.exists():
            save_config(config)
        return config


def remember_practice_day(practice_id):
    day = practice_date(practice_id)
    if day is None:
        return
    try:
        with CONFIG_LOCK:
            config = read_config()
            if day in config["practice_days"]:
                return
            config["practice_days"] = sorted([*config["practice_days"], day])
            save_config(config)
    except (OSError, ValueError):
        traceback.print_exc()


def config_status(config):
    days = set(config["practice_days"])
    for archive in RECORDINGS_DIR.glob("*.zip"):
        if re.fullmatch(PRACTICE_ID, archive.stem) and archive.is_file() and not archive.is_symlink():
            day = practice_date(archive.stem)
            if day:
                days.add(day)
    return {"hide_background": config["hide_background"], "days": len(days),
            "can_hide_background": can_control_console()}


def read_ai_evidence(practice_id):
    archive = RECORDINGS_DIR / f"{practice_id}.zip"
    with ARCHIVE_LOCK:
        revision = archive_revision(archive)
        with ZipFile(archive) as package:
            report = package.getinfo("report.md")
            if report.file_size > 65_536:
                raise ValueError("评估报告太大。请重新录制较短的内容。")
            raw = {}
            if "result.json" in package.namelist():
                source = package.getinfo("result.json")
                if source.file_size > 2_097_152:
                    raise ValueError("评估数据太大。请重新录制较短的内容。")
                raw = json.loads(package.read(source))
                if not isinstance(raw, dict):
                    raise ValueError("评估数据格式无效。")
            return package.read(report).decode("utf-8"), raw, revision


def archive_revision(archive):
    if archive.is_symlink():
        raise FileNotFoundError(archive)
    stat = archive.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def save_ai_feedback(practice_id, revision, feedback):
    model = feedback["model_label"]
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", model).strip(" .")
    filename = f"{safe_name} AI评价.md"
    exercise = feedback["next_task"]
    heading = "建议跟读" if exercise["type"] == "read_aloud" else "口语题目"
    effort = feedback.get("effort")
    details = [
        f"# {model} AI评价",
        "",
        f"- 练习编号：{practice_id}",
        f"- 模型：`{feedback['model']}`",
        f"- 评价时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
    ]
    if effort in EFFORTS:
        details.append(f"- 推理强度：{EFFORTS[effort]}")
    details.extend(["", "## 本次评价", "", feedback["feedback"], "", f"## {heading}", "", exercise["text"], ""])
    archive = RECORDINGS_DIR / f"{practice_id}.zip"
    with ARCHIVE_LOCK:
        if archive_revision(archive) != revision:
            raise ValueError("练习 ZIP 在评价期间已被修改。")
        temporary = NamedTemporaryFile(prefix=".saving-ai-", suffix=".tmp", dir=RECORDINGS_DIR, delete=False)
        staging = Path(temporary.name)
        try:
            with temporary, ZipFile(archive) as original, ZipFile(temporary, "w", compression=ZIP_DEFLATED) as updated:
                updated.comment = original.comment
                for member in original.infolist():
                    if member.filename != filename:
                        with original.open(member) as source, updated.open(copy(member), "w") as destination:
                            copyfileobj(source, destination)
                updated.writestr(filename, "\n".join(details))
            if archive_revision(archive) != revision:
                raise ValueError("练习 ZIP 在保存期间已被修改。")
            staging.replace(archive)
        finally:
            staging.unlink(missing_ok=True)
    return filename


def enrich_ai_settings(settings):
    for provider in settings["providers"]:
        for suffix in AVATAR_TYPES:
            name = f"{provider['id']}{suffix}"
            if (APP_DIR / "avatars" / name).is_file():
                provider["avatar"] = f"/avatars/{name}"
                break
    return settings


class RecorderHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    @property
    def host(self):
        return f"127.0.0.1:{self.server.server_port}"

    def log_request(self, code="-", size="-"):
        self.log_message('"%s" %s %s', self.requestline.partition("?")[0], code, size)

    def respond(self, status, content_type, body, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "microphone=(self)")
        policy = "default-src 'self'; style-src 'self' 'unsafe-inline'; media-src blob: 'self'; frame-ancestors 'none'"
        self.send_header("Content-Security-Policy", policy)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def json_response(self, status, **payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.respond(status, "application/json; charset=utf-8", body)

    def is_local_action(self):
        return (self.headers.get("Host") == self.host
                and self.headers.get("Origin") in (None, f"http://{self.host}")
                and self.headers.get("X-Pronounce-Request") == "1")

    def do_GET(self):
        if self.headers.get("Host") != self.host:
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path == "/":
            self.respond(200, "text/html; charset=utf-8", (APP_DIR / "pronounce_ui.html").read_bytes())
        elif path == "/recorder.js":
            self.respond(200, "text/javascript; charset=utf-8", (APP_DIR / "pronounce_recorder.js").read_bytes())
        elif path == "/instance":
            self.json_response(200, instance=INSTANCE_KEY)
        elif path == "/api/session/events":
            if (self.headers.get("Origin") not in (None, f"http://{self.host}")
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
                self.send_error(403)
            elif self.server.page_sessions is None:
                self.respond(204, "text/event-stream", b"")
            else:
                self.server.page_sessions.stream(self)
        elif path == "/api/ai/settings":
            try:
                settings = enrich_ai_settings(settings_status())
            except AIError as error:
                self.json_response(error.status, error=str(error))
            else:
                self.json_response(200, **settings)
        elif path in ("/api/config", "/api/practice-stats"):
            try:
                with CONFIG_LOCK:
                    config = read_config()
                status = config_status(config)
            except (OSError, ValueError, RecursionError):
                self.json_response(503, error="暂时无法读取练习设置。")
            else:
                self.json_response(200, **(status if path == "/api/config" else {"days": status["days"]}))
        elif path == "/practices":
            try:
                items = list_practices()
            except OSError:
                self.json_response(503, error="暂时无法读取已保存记录。")
            else:
                self.json_response(200, items=items)
        else:
            avatar = AVATAR_PATH.fullmatch(path)
            if avatar:
                self.download_avatar(avatar[1])
                return
            download = DOWNLOAD_PATH.fullmatch(path)
            if download:
                self.download_practice(*download.groups())
            else:
                self.send_error(404)

    def download_avatar(self, name):
        path = APP_DIR / "avatars" / name
        try:
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError(path)
            contents = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        self.respond(200, AVATAR_TYPES[path.suffix], contents)

    def download_practice(self, practice_id, name):
        archive = RECORDINGS_DIR / f"{practice_id}.zip"
        try:
            with ARCHIVE_LOCK:
                if archive.is_symlink():
                    raise FileNotFoundError(archive)
                if name == "archive.zip":
                    body = archive.read_bytes()
                elif archive.is_file():
                    with ZipFile(archive) as package:
                        body = package.read(name)
                else:
                    legacy_file = RECORDINGS_DIR / practice_id / name
                    if legacy_file.is_symlink() or legacy_file.parent.is_symlink():
                        raise FileNotFoundError(legacy_file)
                    body = legacy_file.read_bytes()
        except (FileNotFoundError, KeyError):
            self.send_error(404)
            return
        except (BadZipFile, CompressionError, OSError, RuntimeError):
            self.send_error(422, "Unable to read the saved ZIP")
            return
        if name == "archive.zip":
            self.respond(200, "application/zip", body, archive.name)
            return
        content_type = "audio/wav" if name == "recording.wav" else "text/markdown; charset=utf-8"
        self.respond(200, content_type, body, f"{practice_id}-{name}")

    def run_archive_action(self, practice_id, *, recycle):
        archive = RECORDINGS_DIR / f"{practice_id}.zip"
        try:
            with ARCHIVE_LOCK:
                if archive.is_symlink() or not archive.is_file():
                    raise FileNotFoundError(archive)
                if recycle:
                    from pronounce_recycle import recycle_file

                    remember_practice_day(practice_id)
                    recycle_file(archive)
                else:
                    os.startfile(archive)
        except ImportError:
            traceback.print_exc()
            self.json_response(503, error="回收站组件未就绪，请重新运行「开始练习.cmd」补装依赖。")
        except OSError as failure:
            if isinstance(failure, FileNotFoundError) and not archive.is_file():
                self.json_response(404, error="这份 ZIP 已不存在，请刷新记录。")
                return
            traceback.print_exc()
            error = ("Windows 无法确认回收此 ZIP，操作未完成。请检查所在磁盘的回收站设置或文件占用情况。" if recycle
                     else "Windows 无法打开 ZIP，请检查 ZIP 文件的默认应用。")
            self.json_response(503, error=error)
        else:
            self.json_response(200, id=practice_id)

    def do_DELETE(self):
        if not self.is_local_action():
            self.json_response(403, error="请从本机录音页面管理已保存记录。")
            return
        download = DOWNLOAD_PATH.fullmatch(urlsplit(self.path).path)
        if not download or download[2] != "archive.zip":
            self.json_response(404, error="未找到这份 ZIP。")
            return
        self.run_archive_action(download[1], recycle=True)

    def do_POST(self):
        if not self.is_local_action():
            self.json_response(403, error="请从本机录音页面发起操作。")
            return
        request = urlsplit(self.path)
        if request.path == "/api/ai/evaluate":
            self.evaluate_practice_with_ai()
            return
        if request.path == "/api/ai/select":
            self.select_ai()
            return
        if request.path == "/api/config":
            self.update_config()
            return
        if request.path == "/api/history/open-directory":
            try:
                RECORDINGS_DIR.mkdir(exist_ok=True)
                os.startfile(RECORDINGS_DIR)
            except OSError:
                self.json_response(503, error="Windows 无法打开「口语练习记录」文件夹，请检查访问权限。")
            else:
                self.json_response(200, opened=True)
            return
        open_file = OPEN_PATH.fullmatch(request.path)
        if open_file:
            self.run_archive_action(open_file[1], recycle=False)
            return
        if request.path not in ASSESSMENT_DEFAULTS:
            self.json_response(404, error="未找到评估接口。")
            return
        if self.headers.get_content_type() != "audio/wav":
            self.json_response(415, error="请在录音页面重新录制 WAV。")
            return
        query = parse_qs(request.query, keep_blank_values=True)
        source_text = query.get("text", [""])[0].strip()
        topic = query.get("topic", [""])[0].strip()
        mode = query.get("mode", ["read" if source_text else "free"])[0]
        if mode not in ("read", "free") or (mode == "read" and topic) or (mode == "free" and source_text):
            self.json_response(400, error="朗读模式填写英文原文，自由模式填写口语题目。")
            return
        if mode == "read" and (len(source_text) > 500 or not re.search(r"[a-zA-Z]", source_text)):
            self.json_response(400, error="请输入不超过 500 字符的英文朗读原文。")
            return
        if len(topic) > 500:
            self.json_response(400, error="口语题目最多填写 500 字符。")
            return
        save_flag = query.get("save_wav", [ASSESSMENT_DEFAULTS[request.path]])[0]
        if save_flag not in ("0", "1") or (request.path == "/assess/report-only" and save_flag != "0"):
            self.json_response(400, error="请将 save_wav 设为 0（仅保存报告）或 1（同时保存录音）。")
            return
        save_wav = save_flag == "1"
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 44 <= length <= MAX_BYTES:
                raise ValueError
        except ValueError:
            self.json_response(400, error="录音文件大小不符合要求。请重新录音。")
            return
        try:
            wav_bytes = self.rfile.read(length)
            if len(wav_bytes) != length:
                raise ValueError("录音上传不完整。请重试。")
            pcm, duration = read_pcm(wav_bytes)
        except (wave.Error, EOFError, TimeoutError):
            self.json_response(400, error="读取录音失败。请重新录音。")
            return
        except ValueError as error:
            self.json_response(400, error=str(error))
            return
        if not ASSESSMENT_LOCK.acquire(blocking=False):
            self.json_response(409, error="另一段录音正在评估，请等它完成后再试。")
            return
        try:
            if self.server.stopping:
                self.json_response(503, error="录音工具正在退出。")
                return
            self.assess_and_save(wav_bytes, pcm, source_text, duration, save_wav, topic)
        finally:
            ASSESSMENT_LOCK.release()

    def read_json_request(self):
        if self.headers.get_content_type() != "application/json":
            raise AIError(415, "请发送 JSON 请求。")
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 1 <= length <= 4096:
                raise ValueError
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError
            request = json.loads(body)
            if not isinstance(request, dict):
                raise ValueError
        except (ValueError, TimeoutError, RecursionError):
            raise AIError(400, "无法读取请求。") from None
        return request

    def update_config(self):
        try:
            value = self.read_json_request().get("hide_background")
        except AIError as error:
            self.json_response(error.status, error=str(error))
            return
        if not isinstance(value, bool):
            self.json_response(400, error="请选择是否隐藏后台。")
            return
        try:
            with CONFIG_LOCK:
                config = read_config()
                set_console_hidden(value)
                previous = config["hide_background"]
                config["hide_background"] = value
                try:
                    save_config(config)
                except OSError:
                    with suppress(OSError):
                        set_console_hidden(previous)
                    raise
            self.json_response(200, **config_status(config))
        except (OSError, ValueError, RecursionError):
            traceback.print_exc()
            self.json_response(503, error="暂时无法切换后台显示，请通过「开始练习.cmd」启动并重试。")

    def select_ai(self):
        try:
            request = self.read_json_request()
            provider, model = request.get("provider"), request.get("model", "")
            if not isinstance(provider, str) or not isinstance(model, str):
                raise AIError(400, "请选择 AI 模型。")
            settings = enrich_ai_settings(select_provider(provider, model))
        except AIError as error:
            self.json_response(error.status, error=str(error))
        else:
            self.json_response(200, **settings)

    def evaluate_practice_with_ai(self):
        try:
            request = self.read_json_request()
            practice_id, provider, effort, model = (request.get(name, "") for name in ("id", "provider", "effort", "model"))
            if (not isinstance(practice_id, str) or not re.fullmatch(PRACTICE_ID, practice_id)
                    or not all(isinstance(value, str) for value in (provider, effort, model))):
                raise AIError(400, "未识别到本次评估记录或 AI 选项。")
        except AIError as error:
            self.json_response(error.status, error=str(error))
            return
        if not AI_LOCK.acquire(blocking=False):
            self.json_response(409, error="正在生成另一份 AI 评价，请稍后再试。")
            return
        try:
            if self.server.stopping:
                self.json_response(503, error="录音工具正在退出。")
                return
            try:
                report, result, revision = read_ai_evidence(practice_id)
            except FileNotFoundError:
                self.json_response(404, error="这次评估的 ZIP 已不存在。请重新生成评估。")
                return
            except (BadZipFile, CompressionError, OSError, KeyError, ValueError, RuntimeError):
                self.json_response(422, error="无法读取本次评估的报告或原始结果。")
                return
            try:
                feedback = generate_feedback(report, result, provider, effort, model)
            except AIError as error:
                self.json_response(error.status, error=str(error))
                return
            try:
                feedback["archive_entry"] = save_ai_feedback(practice_id, revision, feedback)
            except FileNotFoundError:
                feedback["archive_error"] = "评价已生成，本次 ZIP 已不存在，评价未存入。"
            except ValueError:
                feedback["archive_error"] = "评价已生成，本次 ZIP 在评价期间发生变化，评价未存入。"
            except (BadZipFile, CompressionError, RuntimeError):
                traceback.print_exc()
                feedback["archive_error"] = "评价已生成，这份 ZIP 无法重新打包，评价未存入。"
            except OSError:
                traceback.print_exc()
                feedback["archive_error"] = "评价已生成，暂时无法写入 ZIP。请关闭正在打开这份 ZIP 的窗口后重试。"
            self.json_response(200, **feedback)
        finally:
            AI_LOCK.release()

    def assess_and_save(self, wav_bytes, pcm, source_text, duration, save_wav, topic=""):
        try:
            result = assess_audio(pcm, source_text)
            summary = make_summary(result, source_text, duration, topic)
        except ImportError as error:
            traceback.print_exc()
            name = error.name or "OpenPronounce"
            self.json_response(503, error=f"当前 Python 无法加载 {name}。请查看启动窗口，录音仍可下载。")
            return
        except Exception:
            traceback.print_exc()
            self.json_response(503, error="发音评估未完成。若首次评分且模型尚未缓存，请确认网络可用。详细错误请查看启动窗口。")
            return

        try:
            practice_id = save_practice(wav_bytes, summary, result, save_wav)
        except OSError:
            traceback.print_exc()
            self.json_response(503, summary=summary,
                               error="评分已完成，ZIP 保存失败。请检查「口语练习记录」的写入权限和磁盘空间。")
            return
        except (TypeError, ValueError):
            traceback.print_exc()
            self.json_response(503, summary=summary, error="评分已完成，原始结果无法写入 ZIP。详细错误请查看启动窗口。")
            return
        remember_practice_day(practice_id)
        self.json_response(200, summary=summary, id=practice_id, has_wav=save_wav, archive=True)


class RecorderServer(ThreadingHTTPServer):
    allow_reuse_address = False
    page_sessions = None
    stopping = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def existing_instance(port_file):
    # The owner may still be binding its socket when a second launcher starts.
    for _ in range(15):
        try:
            port = int(port_file.read_text(encoding="ascii"))
            if 1 <= port <= 65535:
                with closing(HTTPConnection("127.0.0.1", port, timeout=0.5)) as connection:
                    connection.request("GET", "/instance")
                    response = connection.getresponse()
                    if response.status == 200 and json.loads(response.read(256)) == {"instance": INSTANCE_KEY}:
                        return f"http://127.0.0.1:{port}/"
        except (OSError, ValueError, HTTPException):
            pass
        sleep(0.15)
    return None


def serve_recorder(port_file, open_browser):
    try:
        server = RecorderServer(("127.0.0.1", 8765), RecorderHandler)
    except OSError:
        server = RecorderServer(("127.0.0.1", 0), RecorderHandler)
    with server:
        def stop_when_browser_idle():
            server.stopping = True
            server.shutdown()

        if open_browser:
            server.page_sessions = PageSessions(stop_when_browser_idle)
        try:
            config = initialize_config()
            if open_browser and can_control_console():
                set_console_hidden(config["hide_background"])
        except (OSError, ValueError, RecursionError):
            traceback.print_exc()
            print("无法初始化练习设置，请检查 config.json 或旧版练习天数文件。", file=sys.stderr)
        url = f"http://127.0.0.1:{server.server_port}/"
        port_file.write_text(str(server.server_port), encoding="ascii")
        print(f"Python {sys.version.split()[0]}: {sys.executable}")
        print(f"录音页面 {url}\n保持此窗口开启，按 Ctrl+C 退出。", flush=True)
        if open_browser:
            def open_practice_page():
                if not webbrowser.open(url):
                    if can_control_console():
                        with suppress(OSError):
                            set_console_hidden(False)
                    print(f"无法自动打开浏览器，请手动访问 {url}", flush=True)

            Thread(target=open_practice_page, daemon=True).start()
        try:
            if server.page_sessions is not None:
                server.page_sessions.start()
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stopping = True
            if server.page_sessions is not None:
                server.page_sessions.close()
            # Let an in-flight local assessment or AI archive write finish.
            with ASSESSMENT_LOCK, AI_LOCK:
                pass
            port_file.unlink(missing_ok=True)


def main():
    import msvcrt

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Only start the local server")
    args = parser.parse_args()
    port_file = APP_DIR / ".pronounce-run-port"
    with open_hidden_lock(APP_DIR / ".pronounce-run.lock") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            url = existing_instance(port_file)
            if not url:
                print("录音工具正在启动，请稍候或使用已打开的窗口。", file=sys.stderr)
                return 1
            print(f"录音工具已运行 {url}", flush=True)
            if not args.no_browser:
                webbrowser.open(url)
        else:
            serve_recorder(port_file, not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
