"""오디오 믹스 회귀 테스트.

ffmpeg 9.0 의 aac 인코더(`format_out_*`)는 채널 레이아웃이 비어 있는 링크를
받아주지 않아 "Cannot select channel layout ..." 으로 믹스가 통째로 실패했다.
여기서는 (1) 필터그래프가 스테레오 레이아웃과 `-ac 2` 를 항상 명시하는지,
(2) 같은 효과음이 여러 컷에서 반복될 때 입력 스트림을 중복 소비하지 않는지,
(3) 모노/스테레오/5.1 과 여러 샘플레이트가 섞여도 실제 ffmpeg 로 믹스가 되는지를
확인한다.
"""
import re
import subprocess
from pathlib import Path

import pytest

from app import tts
from app.catalog import Catalog
from app.config import ffmpeg_available, ffmpeg_bin, load_settings
from app.planner import demo_plan
from app.renderer import VideoRenderer, probe_media, render

needs_ffmpeg = pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg 없음")


def _prepare(settings, ranks: int):
    """무음 TTS 를 붙이고 시작 시각까지 채운 타임라인."""
    catalog = Catalog.load(settings)
    timeline = demo_plan("테스트 키보드", "반말", catalog, ranks)
    tts.synthesize_segments(timeline.segments, settings)
    cursor = 0.0
    for segment in timeline.segments:
        segment.start = cursor
        cursor += segment.duration
    timeline.total_duration = cursor
    return timeline


def _graph(command) -> str:
    return command[command.index("-filter_complex") + 1]


def _audio_stream_line(path: Path) -> str:
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True)
    return next((line.strip() for line in result.stderr.splitlines() if "Audio:" in line), "")


def _max_volume(path: Path) -> str:
    result = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    return next((line.split("max_volume:")[1].strip()
                 for line in result.stderr.splitlines() if "max_volume:" in line), "")


@pytest.fixture()
def repeated_sfx_timeline(settings):
    """모든 컷이 같은 효과음(ding.wav)을 쓰는 타임라인 → 입력 스트림 재사용 유도."""
    timeline = _prepare(settings, 5)
    for segment in timeline.segments:
        segment.sfx = "ding.wav"
    return timeline


def test_audio_command_pins_stereo_layout(settings, repeated_sfx_timeline):
    catalog = Catalog.load(settings)
    renderer = VideoRenderer(settings, catalog)
    command = renderer._audio_command(repeated_sfx_timeline, Path(settings.output_dir) / "mix.m4a")
    graph = _graph(command)

    assert graph.endswith("aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[aout]")
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in graph
    # 출력 인자에도 채널 수를 고정해 aac 인코더와 레이아웃 협상이 흔들리지 않게 한다.
    assert command[command.index("-ac") + 1] == "2"
    assert graph.count("channel_layouts=stereo") >= len(repeated_sfx_timeline.segments) + 1


def test_audio_command_splits_reused_sfx_stream(settings, repeated_sfx_timeline):
    catalog = Catalog.load(settings)
    renderer = VideoRenderer(settings, catalog)
    command = renderer._audio_command(repeated_sfx_timeline, Path(settings.output_dir) / "mix.m4a")
    graph = _graph(command)

    uses = len(repeated_sfx_timeline.segments)
    assert f"asplit={uses}" in graph, "같은 효과음 입력은 asplit 으로 나눠야 한다"

    # 어떤 입력 스트림도 필터 체인에서 두 번 직접 소비되면 안 된다.
    for stream in {int(n) for n in re.findall(r"\[(\d+):a\]", graph)}:
        assert graph.count(f"[{stream}:a]") == 1, f"[{stream}:a] 가 중복 사용됨"


@needs_ffmpeg
def test_mix_with_repeated_sfx_and_bgm(settings, repeated_sfx_timeline):
    catalog = Catalog.load(settings)
    out = Path(settings.output_dir) / "mix.m4a"
    VideoRenderer(settings, catalog)._build_audio(repeated_sfx_timeline, out)

    assert out.exists() and out.stat().st_size > 5_000
    line = _audio_stream_line(out)
    assert ", stereo" in line, line
    assert _max_volume(out) not in ("", "-inf dB")


@needs_ffmpeg
def test_mix_without_bgm(settings, repeated_sfx_timeline):
    silent_bgm = Path(settings.bgm_dir) / ".." / "no-bgm"
    silent_bgm.mkdir(parents=True, exist_ok=True)
    settings = settings.copy(bgm_dir=str(silent_bgm.resolve()))
    catalog = Catalog.load(settings)
    out = Path(settings.output_dir) / "mix-nobgm.m4a"
    VideoRenderer(settings, catalog)._build_audio(repeated_sfx_timeline, out)

    assert out.exists() and out.stat().st_size > 5_000
    assert ", stereo" in _audio_stream_line(out)


@needs_ffmpeg
def test_render_video_with_repeated_sfx(settings, repeated_sfx_timeline):
    catalog = Catalog.load(settings)
    out = Path(settings.output_dir) / "render.mp4"
    render(repeated_sfx_timeline, settings, out, catalog)

    info = probe_media(out)
    assert info["has_audio"] is True
    assert ", stereo" in _audio_stream_line(out)
    assert info["duration"] == pytest.approx(repeated_sfx_timeline.total_duration, abs=0.7)


def _make_wav(path: Path, layout: str, rate: int, seconds: float, freq: int = 440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    source = f"sine=frequency={freq}:duration={seconds}:sample_rate={rate}"
    if layout != "mono":
        source = f"{source},aformat=channel_layouts={layout}"
    result = subprocess.run(
        [ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", source,
         "-c:a", "pcm_s16le", str(path)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    return path


@needs_ffmpeg
def test_mix_with_mixed_channel_layouts(tmp_path):
    """모노/스테레오/5.1 과 8k·24k·44.1k·48k 샘플레이트가 섞여도 믹스가 되어야 한다."""
    from app.planner import Segment, Timeline

    sfx_dir = tmp_path / "sfx"
    bgm_dir = tmp_path / "bgm"
    tts_dir = tmp_path / "tts"
    _make_wav(sfx_dir / "mono.wav", "mono", 44100, 0.4, 900)
    _make_wav(sfx_dir / "stereo.wav", "stereo", 48000, 0.3, 1100)
    _make_wav(sfx_dir / "surround.wav", "5.1", 44100, 0.5, 700)
    _make_wav(bgm_dir / "loop.wav", "5.1", 44100, 3.0, 120)
    voices = [
        _make_wav(tts_dir / "mono24.wav", "mono", 24000, 2.5, 300),
        _make_wav(tts_dir / "stereo48.wav", "stereo", 48000, 2.0, 350),
        _make_wav(tts_dir / "mono8.wav", "mono", 8000, 1.8, 400),
        _make_wav(tts_dir / "surround44.wav", "5.1", 44100, 2.2, 450),
    ]
    settings = load_settings(
        memes_dir=tmp_path / "memes", sfx_dir=sfx_dir, bgm_dir=bgm_dir,
        output_dir=tmp_path / "output", cache_dir=tmp_path / "cache",
    ).copy(provider="demo", api_key="", tts_engine="silent",
           width=270, height=480, fps=8, crf=35, preset="ultrafast")
    settings.ensure_dirs()

    segments = [
        Segment(kind="hook", name="오프닝", narration="인트로", caption="인트로",
                sfx="mono.wav", duration=3.0, start=0.0, audio_path=str(voices[0])),
        Segment(kind="item", name="항목", narration="하나", caption="하나", rank=3,
                sfx="mono.wav", duration=3.0, start=3.0, audio_path=str(voices[1])),
        Segment(kind="item", name="항목", narration="둘", caption="둘", rank=2,
                sfx="stereo.wav", duration=3.0, start=6.0, audio_path=str(voices[2])),
        Segment(kind="item", name="항목", narration="셋", caption="셋", rank=1,
                sfx="surround.wav", duration=3.0, start=9.0, audio_path=str(voices[3])),
        Segment(kind="outro", name="마무리", narration="끝", caption="끝",
                sfx="missing.wav", duration=3.0, start=12.0, audio_path=str(voices[0])),
    ]
    timeline = Timeline(topic="테스트", title="테스트", segments=segments, total_duration=15.0)

    out = Path(settings.output_dir) / "odd.m4a"
    VideoRenderer(settings, Catalog.load(settings))._build_audio(timeline, out)

    assert out.exists() and out.stat().st_size > 5_000
    assert ", stereo" in _audio_stream_line(out)
    assert _max_volume(out) not in ("", "-inf dB")
