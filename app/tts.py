"""나레이션 TTS.

- 기본: `edge-tts` (마이크로소프트 신경망 음성, 무료·키 불필요)
- 항상 48kHz 모노 WAV 로 정규화해서 저장하고, 길이는 `wave` 모듈로 **정확히** 잰다.
  (컷 타이밍이 음성에 딱 붙는 게 랭킹 쇼츠의 생명이라 샘플 단위로 계산한다.)
- 네트워크/서비스 오류가 나면 조용한 오디오로 대체해 렌더가 멈추지 않게 한다.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Callable, Iterable, Optional

from .config import VOICES, Settings, ffmpeg_bin, ffprobe_bin

SAMPLE_RATE = 48000
CHARS_PER_SEC = 5.0  # 한국어 edge-tts 기본 속도 근사치


class TTSError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# 길이 측정
# --------------------------------------------------------------------------- #
def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        frames = handle.getnframes()
        rate = handle.getframerate() or SAMPLE_RATE
    return frames / float(rate)


def probe_duration(path: Path) -> float:
    """ffprobe 가 있으면 ffprobe, 없으면 ffmpeg 로 디코딩해 샘플 수로 잰다."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        try:
            return wav_duration(path)
        except (wave.Error, EOFError):
            pass
    probe = ffprobe_bin()
    if probe:
        result = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True,
        )
        try:
            return float(result.stdout.strip())
        except ValueError:
            pass
    # ffmpeg 로 raw PCM 을 파이프로 받아 바이트 수로 계산
    result = subprocess.run(
        [ffmpeg_bin(), "-v", "error", "-i", str(path), "-f", "s16le",
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True,
    )
    return len(result.stdout) / (2 * SAMPLE_RATE)


# --------------------------------------------------------------------------- #
# 무음/추정 길이 오디오 (오프라인 폴백)
# --------------------------------------------------------------------------- #
def estimate_duration(text: str, rate: str = "+8%") -> float:
    clean = re.sub(r"\s+", " ", text or "").strip()
    try:
        factor = 1.0 + int(rate.strip().rstrip("%")) / 100.0
    except ValueError:
        factor = 1.0
    factor = max(0.5, factor)
    seconds = len(clean) / (CHARS_PER_SEC * factor)
    return max(0.9, seconds + 0.35)


def write_silence(path: Path, seconds: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(max(0.2, seconds) * SAMPLE_RATE)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(b"\x00\x00" * frames)
    return path


# --------------------------------------------------------------------------- #
# edge-tts
# --------------------------------------------------------------------------- #
def _edge_synthesize(text: str, mp3_path: Path, settings: Settings, retries: int = 2) -> None:
    import edge_tts

    async def run() -> None:
        communicate = edge_tts.Communicate(
            text,
            settings.tts_voice,
            rate=settings.tts_rate,
            volume=settings.tts_volume,
            pitch=settings.tts_pitch,
        )
        await communicate.save(str(mp3_path))

    last_error: Optional[Exception] = None
    for _ in range(retries + 1):
        try:
            asyncio.run(run())
            if mp3_path.exists() and mp3_path.stat().st_size > 800:
                return
            last_error = TTSError("오디오 데이터가 비었습니다")
        except Exception as exc:  # 네트워크/서비스 오류 전부
            last_error = exc
    raise TTSError(f"edge-tts 실패: {last_error}")


def _to_wav(source: Path, target: Path) -> None:
    # 앞뒤 무음만 잘라낸다(중간 호흡은 그대로). edge-tts 는 문장 끝에 0.5초 안팢의
    # 여백을 붙이는데, 그대로 두면 컷마다 영상이 늘어진다.
    trim = (
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,"
        "areverse,"
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.06,"
        "areverse"
    )
    result = subprocess.run(
        [ffmpeg_bin(), "-y", "-loglevel", "error", "-i", str(source),
         "-af", trim,
         "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(target)],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not target.exists():
        raise TTSError(f"WAV 변환 실패: {result.stderr[-300:]}")


def cache_key(text: str, settings: Settings) -> str:
    raw = "|".join([
        "v2",
        settings.tts_engine, settings.tts_voice, settings.tts_rate,
        settings.tts_volume, settings.tts_pitch, text.strip(),
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def synthesize(
    text: str,
    settings: Settings,
    cache_dir: Optional[Path] = None,
    use_cache: bool = True,
    allow_fallback: bool = True,
) -> tuple[Path, float, Optional[str]]:
    """문장 하나를 WAV 로 만든다.

    반환: (wav_path, duration_seconds, warning)
    """
    text = (text or "").strip()
    if not text:
        raise TTSError("빈 텍스트")

    cache_dir = Path(cache_dir or settings.cache_dir / "tts")
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = cache_key(text, settings)
    wav_path = cache_dir / f"{key}.wav"
    warning: Optional[str] = None

    if use_cache and wav_path.exists() and wav_path.stat().st_size > 1000:
        try:
            return wav_path, wav_duration(wav_path), None
        except (wave.Error, EOFError):
            wav_path.unlink(missing_ok=True)

    if settings.tts_engine == "edge":
        mp3_path = cache_dir / f"{key}.mp3"
        try:
            _edge_synthesize(text, mp3_path, settings)
            _to_wav(mp3_path, wav_path)
            mp3_path.unlink(missing_ok=True)
            return wav_path, wav_duration(wav_path), None
        except Exception as exc:
            mp3_path.unlink(missing_ok=True)
            if not allow_fallback:
                raise
            warning = f"edge-tts 실패로 무음 대체: {exc}"
            write_silence(wav_path, estimate_duration(text, settings.tts_rate))
            return wav_path, wav_duration(wav_path), warning
    else:
        write_silence(wav_path, estimate_duration(text, settings.tts_rate))
        return wav_path, wav_duration(wav_path), None


def synthesize_segments(
    segments: Iterable,
    settings: Settings,
    progress: Optional[Callable[[float, str], None]] = None,
) -> list[str]:
    """타임라인의 모든 세그먼트에 오디오를 붙이고 duration/start 를 채운다."""
    segments = list(segments)
    warnings: list[str] = []
    total = len(segments)
    for index, segment in enumerate(segments):
        path, duration, warning = synthesize(
            segment.narration, settings, cache_dir=Path(settings.cache_dir) / "tts"
        )
        if warning:
            warnings.append(warning)
        segment.audio_path = str(path)
        segment.duration = max(0.9, duration + settings.voice_gap + settings.voice_lead)
        if progress:
            progress((index + 1) / max(1, total), f"나레이션 {index + 1}/{total}")
    return warnings


def voices() -> dict[str, str]:
    return dict(VOICES)


def tts_status(settings: Settings) -> dict:
    return {
        "engine": settings.tts_engine,
        "voice": settings.tts_voice,
        "rate": settings.tts_rate,
        "voices": voices(),
        "cache_dir": str(Path(settings.cache_dir) / "tts"),
    }
