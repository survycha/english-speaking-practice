"""Validate PCM audio, call the scoring engine, and format practice reports."""

from io import BytesIO
from pathlib import Path
import wave


SAMPLE_RATE = 16_000
MAX_SECONDS = 120
MAX_BYTES = MAX_SECONDS * SAMPLE_RATE * 2 + 1024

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
    try:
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
    except (wave.Error, EOFError) as error:
        raise ValueError("读取录音失败。请重新录音。") from error
    return pcm, duration


class ModelCacheError(OSError):
    """A scoring model is missing and could not be downloaded."""


def _model_cache_missing(error, source_text):
    from huggingface_hub import try_to_load_from_cache
    from huggingface_hub.errors import HFValidationError, LocalEntryNotFoundError
    from openpronounce import phones, speech

    cause = error
    while cause is not None:
        if isinstance(cause, LocalEntryNotFoundError):
            return True
        cause = cause.__cause__ or cause.__context__

    # Transformers can omit the original cache-miss exception for processor configs and weights.
    repositories = [phones.PHONE_MODEL_NAME] if phones.is_enabled() else []
    if not source_text or not repositories:
        repositories.append(speech.get_language("en").asr_model)
    required = (
        ("config.json",),
        ("preprocessor_config.json", "processor_config.json"),
        ("vocab.json", "tokenizer.json"),
        ("model.safetensors", "pytorch_model.bin", "model.safetensors.index.json", "pytorch_model.bin.index.json"),
    )
    for repository in repositories:
        if Path(repository).exists():
            continue
        try:
            if any(not any(isinstance(try_to_load_from_cache(repository, filename), str) for filename in alternatives)
                   for alternatives in required):
                return True
        except HFValidationError:
            # A configured local path is not an online model ID.
            continue
    return False


def _assess_with_cache(evaluate, source_text):
    from huggingface_hub import constants

    # The server serializes assessments, so the Hub flag is scoped to one scoring call.
    originally_offline = constants.HF_HUB_OFFLINE
    constants.HF_HUB_OFFLINE = True
    try:
        return evaluate()
    except OSError as error:
        if not _model_cache_missing(error, source_text):
            raise
        if originally_offline:
            raise ModelCacheError("The required speech model is not cached.") from error
    finally:
        constants.HF_HUB_OFFLINE = originally_offline

    try:
        return evaluate()
    except OSError as error:
        if _model_cache_missing(error, source_text):
            raise ModelCacheError("The required speech model could not be downloaded.") from error
        raise


def assess_audio(pcm, source_text):
    import numpy as np
    from openpronounce import assess

    waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if source_text:
        # The trained scores and phone feedback are available with one model.
        return _assess_with_cache(
            lambda: assess(waveform, source_text, lang="en", acoustic=False, transcription=False, prosody=False),
            source_text,
        )
    return _assess_with_cache(lambda: assess(waveform, lang="en"), source_text)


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
