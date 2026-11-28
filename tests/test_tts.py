"""TTS 길이 측정 / 무음 폴백 테스트 (네트워크 불필요)."""
import os
import wave

import pytest

from app import tts
from app.config import load_settings


def test_estimate_duration_scales_with_length():
    short = tts.estimate_duration("짧아요")
    long = tts.estimate_duration("아주 길게 말하는 문장입니다. 두 번째 문장도 있습니다.")
    assert 0.9 <= short < long
    fast = tts.estimate_duration("아주 길게 말하는 문장입니다. 두 번째 문장도 있습니다.", "+30%")
    slow = tts.estimate_duration("아주 길게 말하는 문장입니다. 두 번째 문장도 있습니다.", "-20%")
    assert fast < slow


def test_write_silence_and_duration(tmp_path):
    path = tts.write_silence(tmp_path / "sil.wav", 1.5)
    assert path.exists()
    assert tts.wav_duration(path) == pytest.approx(1.5, abs=0.01)
    with wave.open(str(path), "rb") as handle:
        assert handle.getframerate() == tts.SAMPLE_RATE
        assert handle.getnchannels() == 1


def test_probe_duration_matches_wav(tmp_path):
    path = tts.write_silence(tmp_path / "sil2.wav", 0.8)
    assert tts.probe_duration(path) == pytest.approx(0.8, abs=0.02)


def test_synthesize_silent_engine(tmp_path, settings):
    silent = settings.copy(tts_engine="silent", cache_dir=tmp_path / "cache")
    path, duration, warning = tts.synthesize("안녕하세요 테스트 문장입니다", silent)
    assert path.exists()
    assert duration > 0.5
    assert warning is None


def test_synthesize_caches(tmp_path, settings):
    silent = settings.copy(tts_engine="silent", cache_dir=tmp_path / "cache")
    first, _, _ = tts.synthesize("같은 문장", silent)
    second, _, _ = tts.synthesize("같은 문장", silent)
    assert first == second


def test_synthesize_segments_fills_timing(settings, timeline):
    warnings = tts.synthesize_segments(timeline.segments, settings)
    assert warnings == []
    assert all(seg.audio_path and seg.duration > 0 for seg in timeline.segments)
    assert all(seg.duration >= settings.voice_gap for seg in timeline.segments)


@pytest.mark.skipif(os.environ.get("EDGE_TTS_TEST") != "1", reason="edge-tts 네트워크 테스트 (EDGE_TTS_TEST=1)")
def test_edge_tts_real(tmp_path, settings):
    live = settings.copy(tts_engine="edge", cache_dir=tmp_path / "cache")
    path, duration, warning = tts.synthesize("오늘은 랭킹 쇼츠를 만들어 봅시다.", live, allow_fallback=False)
    assert path.exists() and duration > 0.5 and warning is None
