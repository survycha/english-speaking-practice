from io import BytesIO
import unittest
from unittest.mock import Mock, patch
import wave

from pronounce_scoring import ModelCacheError, SAMPLE_RATE, _assess_with_cache, make_summary, read_pcm


def make_wav(frames, *, rate=SAMPLE_RATE, channels=1):
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(frames * channels * 2))
    return out.getvalue()


class ModelCacheTests(unittest.TestCase):
    def test_cached_scoring_stays_offline_and_restores_hub_mode(self):
        from huggingface_hub import constants

        def assess():
            self.assertTrue(constants.HF_HUB_OFFLINE)
            return {"score": 86}

        with patch.object(constants, "HF_HUB_OFFLINE", False), patch("pronounce_scoring._model_cache_missing") as missing:
            self.assertEqual(_assess_with_cache(assess, "Read this."), {"score": 86})
            self.assertFalse(constants.HF_HUB_OFFLINE)
            missing.assert_not_called()

    def test_only_missing_models_retry_online_once(self):
        from huggingface_hub import constants

        with patch.object(constants, "HF_HUB_OFFLINE", False):
            for cache_missing in (True, False):
                with self.subTest(cache_missing=cache_missing):
                    modes = []

                    def assess():
                        modes.append(constants.HF_HUB_OFFLINE)
                        if len(modes) == 1:
                            raise OSError("local model load failed")
                        return {"score": 86}

                    with patch("pronounce_scoring._model_cache_missing", return_value=cache_missing):
                        if cache_missing:
                            self.assertEqual(_assess_with_cache(assess, "Read this."), {"score": 86})
                        else:
                            with self.assertRaisesRegex(OSError, "local model load failed"):
                                _assess_with_cache(assess, "Read this.")
                    self.assertEqual(modes, [True, False] if cache_missing else [True])
                    self.assertFalse(constants.HF_HUB_OFFLINE)

    def test_explicit_global_offline_mode_does_not_retry_online(self):
        from huggingface_hub import constants

        assess = Mock(side_effect=OSError("missing local model"))
        with patch.object(constants, "HF_HUB_OFFLINE", True), \
                patch("pronounce_scoring._model_cache_missing", return_value=True):
            with self.assertRaises(ModelCacheError):
                _assess_with_cache(assess, "")
            assess.assert_called_once()
            self.assertTrue(constants.HF_HUB_OFFLINE)


class ScoringTests(unittest.TestCase):
    def test_accepts_valid_mono_pcm_at_minimum_duration(self):
        pcm, duration = read_pcm(make_wav(9600))
        self.assertEqual(len(pcm), 19200)
        self.assertEqual(duration, 0.6)

    def test_rejects_invalid_or_incomplete_wav(self):
        for audio, message in [
            (b"bad header", "读取录音失败"),
            (make_wav(16000, rate=8000), "16 kHz"),
            (make_wav(16000, channels=2), "单声道"),
            (make_wav(9599), "0.6"),
            (make_wav(16000)[:-2], "数据不完整"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                read_pcm(audio)

    def test_formats_reading_and_prompt_in_their_respective_modes(self):
        read = make_summary({"reliable": True, "score": 82}, "Take a walk.", 1.4)
        free = make_summary({"reliable": True, "transcribe": "I like autumn."},
                            "", 1.4, "What is your favorite season?")
        self.assertIn("朗读原文：Take a walk.", read)
        self.assertIn("总分 82.0/100", read)
        self.assertIn("口语题目：What is your favorite season?", free)
        self.assertIn("机器转写：I like autumn.", free)

    def test_unreliable_record_explains_cause_without_trusting_score(self):
        summary = make_summary({"reliable": False, "reasons": ["recording silent"], "score": 95}, "", 1.3)
        self.assertIn("几乎没有录到声音", summary)
        self.assertNotIn("95.0/100", summary)
