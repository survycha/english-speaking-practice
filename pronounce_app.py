"""A loopback-only English pronunciation recorder for OpenPronounce 1.1."""

import argparse
from contextlib import ExitStack, closing, suppress
from datetime import date, datetime
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from shutil import copyfileobj
import socket
import sys
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from threading import Lock, Thread
from time import sleep
import traceback
from urllib.parse import parse_qs, urlsplit
import webbrowser
from zlib import error as CompressionError

from pronounce_ai import AIError, PROVIDERS, generate_feedback, history_enabled, select_provider, settings_status
from pronounce_console import can_control_console, set_console_hidden
from pronounce_history import history_context, refresh_progress
from pronounce_lock import open_hidden_lock
from pronounce_records import PRACTICE_ID, RecordStore
from pronounce_scoring import MAX_BYTES, ModelCacheError, assess_audio, make_summary, read_pcm
from pronounce_session import PageSessions


APP_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = APP_DIR / "口语练习记录"
RECORDS = RecordStore(RECORDINGS_DIR, providers=PROVIDERS)
CONFIG_FILE = APP_DIR / "config.json"
LEGACY_PRACTICE_DAYS_FILE = APP_DIR / "practice_days.json"
INSTANCE_KEY = sha256(os.path.normcase(str(APP_DIR)).encode("utf-8")).hexdigest()
DOWNLOAD_PATH = re.compile(rf"/practice/({PRACTICE_ID})/(archive\.zip|report\.md|recording\.wav)")
AVATAR_PATH = re.compile(r"/avatars/([a-z0-9-]+\.(?:png|jpg|webp))")
AVATAR_TYPES = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg"}
ASSESSMENT_DEFAULTS = {"/api/v2/assess": None, "/assess": "1", "/assess/report-only": "0"}
ASSESSMENT_LOCK = Lock()
AI_LOCK = Lock()
RECORDS_LOCK = Lock()
CONFIG_LOCK = Lock()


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


def remember_practice_days(practice_ids):
    days = {practice_date(practice_id) for practice_id in practice_ids} - {None}
    if not days:
        return
    with CONFIG_LOCK:
        config = read_config()
        saved_days = set(config["practice_days"])
        if not days.issubset(saved_days):
            config["practice_days"] = sorted(saved_days | days)
            save_config(config)


def remember_practice_day(practice_id):
    try:
        remember_practice_days((practice_id,))
    except (OSError, ValueError):
        traceback.print_exc()


def config_status():
    with RECORDS_LOCK:
        ids = RECORDS.ids()
        with CONFIG_LOCK:
            config = read_config()
    days = set(config["practice_days"])
    for practice_id in ids:
        day = practice_date(practice_id)
        if day:
            days.add(day)
    return {"hide_background": config["hide_background"], "days": len(days),
            "can_hide_background": can_control_console()}


def enrich_ai_settings(settings):
    for provider in settings["providers"]:
        for suffix in AVATAR_TYPES:
            name = f"{provider['id']}{suffix}"
            if (APP_DIR / "avatars" / name).is_file():
                provider["avatar"] = f"/avatars/{name}"
                break
    return settings


def rebuild_progress():
    """Regenerate local summaries while the caller holds RECORDS_LOCK."""
    try:
        return refresh_progress(RECORDS)
    except (OSError, ValueError, RuntimeError):
        traceback.print_exc()
        return None


class RecorderHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    @property
    def host(self):
        return f"127.0.0.1:{self.server.server_port}"

    def log_request(self, code="-", size="-"):
        self.log_message('"%s" %s %s', self.requestline.partition("?")[0], code, size)

    def send_payload_headers(self, status, content_type, length, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "microphone=(self)")
        policy = "default-src 'self'; style-src 'self' 'unsafe-inline'; media-src blob: 'self'; frame-ancestors 'none'"
        self.send_header("Content-Security-Policy", policy)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()

    def respond(self, status, content_type, body, filename=None):
        self.send_payload_headers(status, content_type, len(body), filename)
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
        elif path == "/api/history/progress":
            with RECORDS_LOCK:
                page = rebuild_progress()
            if page is None:
                self.json_response(503, error="暂时无法生成进步程度，请检查记录目录。")
            else:
                self.respond(200, "text/html; charset=utf-8", page)
        elif path in ("/api/config", "/api/practice-stats"):
            try:
                status = config_status()
            except (OSError, ValueError, RecursionError):
                self.json_response(503, error="暂时无法读取练习设置。")
            else:
                self.json_response(200, **(status if path == "/api/config" else {"days": status["days"]}))
        elif path == "/practices":
            try:
                with RECORDS_LOCK:
                    items = RECORDS.list()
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
        with ExitStack() as resources:
            archive = None
            try:
                with RECORDS_LOCK:
                    if name == "archive.zip":
                        archive = resources.enter_context(SpooledTemporaryFile(max_size=2 * 1024 * 1024))
                        RECORDS.export(practice_id, archive)
                        length = archive.tell()
                        archive.seek(0)
                    else:
                        body = RECORDS.read(practice_id, name)
            except (FileNotFoundError, KeyError):
                self.json_response(404, error="这份练习记录或其中的文件已不存在。")
                return
            except (CompressionError, OSError, ValueError, RuntimeError):
                self.json_response(422, error="无法读取这份练习记录。请检查文件是否损坏或被占用。")
                return
            if archive is not None:
                with suppress(ConnectionError, TimeoutError):
                    self.send_payload_headers(200, "application/zip", length, f"{practice_id}.zip")
                    copyfileobj(archive, self.wfile)
            else:
                content_type = "audio/wav" if name == "recording.wav" else "text/markdown; charset=utf-8"
                self.respond(200, content_type, body, f"{practice_id}-{name}")

    def recycle_practice(self, practice_id):
        try:
            from pronounce_recycle import recycle_record

            with RECORDS_LOCK:
                record = RECORDS.path(practice_id)
                remember_practice_day(practice_id)
                recycle_record(record)
                rebuild_progress()
        except FileNotFoundError:
            self.json_response(404, error="这份练习记录已不存在，请刷新列表。")
        except ImportError:
            traceback.print_exc()
            self.json_response(503, error="回收站组件未就绪，请重新运行「开始练习.cmd」补装依赖。")
        except OSError:
            traceback.print_exc()
            self.json_response(503, error="Windows 无法确认回收这份练习记录。请检查所在磁盘的回收站设置或文件占用情况。")
        else:
            self.json_response(200, id=practice_id)

    def recycle_practices(self):
        practice_ids = []
        deleted = 0
        try:
            from pronounce_recycle import recycle_record

            with RECORDS_LOCK:
                if self.server.stopping:
                    self.json_response(503, error="录音工具正在退出。", deleted=0, failed=0)
                    return
                practice_ids = RECORDS.ids()
                remember_practice_days(practice_ids)
                for practice_id in practice_ids:
                    try:
                        recycle_record(RECORDS.path(practice_id))
                    except OSError:
                        traceback.print_exc()
                    else:
                        deleted += 1
                if deleted:
                    rebuild_progress()
        except (ImportError, OSError, ValueError, RecursionError):
            traceback.print_exc()
            self.json_response(503, error="暂时无法回收已保存记录。请检查练习目录、设置文件和回收站。",
                               deleted=deleted, failed=len(practice_ids) - deleted)
        else:
            failed = len(practice_ids) - deleted
            if failed:
                self.json_response(503, error="有练习记录未能移到回收站。请检查回收站设置或文件占用情况。",
                                   deleted=deleted, failed=failed)
            else:
                self.json_response(200, deleted=deleted)

    def do_DELETE(self):
        if not self.is_local_action():
            self.json_response(403, error="请从本机录音页面管理已保存记录。")
            return
        path = urlsplit(self.path).path
        if path == "/practices":
            self.recycle_practices()
            return
        download = DOWNLOAD_PATH.fullmatch(path)
        if not download or download[2] != "archive.zip":
            self.json_response(404, error="未找到这份练习记录。")
            return
        self.recycle_practice(download[1])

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
                os.startfile(RECORDS.ensure_root())
            except OSError:
                self.json_response(503, error="Windows 无法打开「口语练习记录」文件夹，请检查访问权限。")
            else:
                self.json_response(200, opened=True)
            return
        if request.path in ASSESSMENT_DEFAULTS:
            self.assess_recording(request.path, request.query)
        else:
            self.json_response(404, error="未找到评估接口。")

    def assess_recording(self, path, query_string):
        if self.headers.get_content_type() != "audio/wav":
            self.json_response(415, error="请在录音页面重新录制 WAV。")
            return
        query = parse_qs(query_string, keep_blank_values=True)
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
        save_flag = query.get("save_wav", [ASSESSMENT_DEFAULTS[path]])[0]
        if save_flag not in ("0", "1") or (path == "/assess/report-only" and save_flag != "0"):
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
        except TimeoutError:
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
            self.json_response(200, **config_status())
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
                with RECORDS_LOCK:
                    metadata, result, revision = RECORDS.read_evidence(practice_id)
            except FileNotFoundError:
                self.json_response(404, error="这次评估的练习记录已不存在。请重新生成评估。")
                return
            except (OSError, ValueError, RuntimeError):
                self.json_response(422, error="无法读取本次评估的结构化记录。")
                return
            try:
                history = None
                if history_enabled():
                    try:
                        with RECORDS_LOCK:
                            history = history_context(RECORDS, practice_id, metadata, result=result)
                    except (OSError, ValueError, RuntimeError):
                        traceback.print_exc()
                feedback = generate_feedback(result, metadata, provider, effort, model,
                                             history=history, goal=request.get("goal", ""))
            except AIError as error:
                self.json_response(error.status, error=str(error))
                return
            try:
                with RECORDS_LOCK:
                    feedback["feedback_file"] = RECORDS.save_feedback(practice_id, revision, feedback)
            except FileNotFoundError:
                feedback["save_error"] = "评价已生成，练习记录已不存在，评价未存入。"
            except (OSError, ValueError, RuntimeError):
                traceback.print_exc()
                feedback["save_error"] = "评价已生成，暂时无法写入练习记录。请检查文件有无变动、损坏或被占用。"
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
        except ModelCacheError:
            traceback.print_exc()
            self.json_response(503, error="所需语音模型的缓存不完整，暂时无法加载。请联网下载模型后再评估，录音仍可回听或下载。")
            return
        except Exception:
            traceback.print_exc()
            self.json_response(503, error="发音评估未完成。详细错误请查看启动窗口，录音仍可回听或下载。")
            return

        try:
            with RECORDS_LOCK:
                practice_id = RECORDS.save(wav_bytes, summary, result, save_wav, source_text=source_text, topic=topic)
                rebuild_progress()
        except OSError:
            traceback.print_exc()
            self.json_response(503, summary=summary,
                               error="评分已完成，记录保存失败。请检查「口语练习记录」的写入权限和磁盘空间。")
            return
        except (TypeError, ValueError):
            traceback.print_exc()
            self.json_response(503, summary=summary, error="评分已完成，原始结果无法写入记录。详细错误请查看启动窗口。")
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
        with RECORDS_LOCK:
            rebuild_progress()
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
            # Let in-flight assessments, AI feedback and record changes finish.
            with ASSESSMENT_LOCK, AI_LOCK, RECORDS_LOCK:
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
