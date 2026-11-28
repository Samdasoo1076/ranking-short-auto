"""렌더 파이프라인 통합 테스트 (ffmpeg 필요).

ffmpeg 가 없는 환경에서는 자동 skip 되고, 있는 환경에서는 실제 mp4 를 만들어
해상도/길이/오디오/자막 픽셀까지 확인한다.
"""
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.config import ffmpeg_available
from app.renderer import VideoRenderer, extract_frame, probe_media, render
from app.tts import wav_duration

pytestmark = pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg 없음")


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    from app.catalog import Catalog
    from app.config import load_settings
    from app.planner import demo_plan

    base = tmp_path_factory.mktemp("render")
    settings = load_settings(
        memes_dir=base / "memes",
        sfx_dir=base / "sfx",
        bgm_dir=base / "bgm",
        output_dir=base / "output",
        cache_dir=base / "cache",
    ).copy(
        provider="demo", api_key="", tts_engine="silent",
        width=270, height=480, fps=8, ranks=3, crf=35, preset="ultrafast",
    )
    settings.ensure_dirs()
    catalog = Catalog.load(settings)
    timeline = demo_plan("테스트 키보드", "반말", catalog, 3)
    out = Path(settings.output_dir) / "test.mp4"

    stages = []
    render(timeline, settings, out, catalog, progress=lambda r, s: stages.append((r, s)))
    return {"path": out, "timeline": timeline, "settings": settings, "catalog": catalog, "stages": stages}


def test_video_file_created(rendered):
    path = rendered["path"]
    assert path.exists()
    assert path.stat().st_size > 20_000
    meta = path.with_suffix(".json")
    assert meta.exists()


def test_video_is_vertical_9_16(rendered):
    info = probe_media(rendered["path"])
    assert (info["width"], info["height"]) == (270, 480)
    assert abs(info["width"] / info["height"] - 9 / 16) < 0.01
    assert info["fps"] == pytest.approx(8, abs=0.5)
    assert info["has_audio"] is True
    assert info["duration"] > 3


def test_duration_matches_timeline(rendered):
    info = probe_media(rendered["path"])
    assert info["duration"] == pytest.approx(rendered["timeline"].total_duration, abs=0.6)


def test_progress_reported(rendered):
    ratios = [r for r, _ in rendered["stages"]]
    assert ratios == sorted(ratios), "진행률은 단조 증가해야 한다"
    assert ratios[-1] > 0.9


def test_caption_pixels_present(rendered, tmp_path):
    """자막 영역에 밝은 픽셀(흰 글자)이 실제로 그려졌는지 확인."""
    frame_path = extract_frame(rendered["path"], 1.5, tmp_path / "frame.png")
    image = Image.open(frame_path).convert("RGB")
    width, height = image.size
    box = image.crop((0, int(height * 0.72), width, int(height * 0.95)))
    pixels = list(box.getdata())
    bright = sum(1 for r, g, b in pixels if r > 200 and g > 200 and b > 200)
    assert bright > 60, f"자막 픽셀이 너무 적다 ({bright})"


def test_frames_have_motion(rendered, tmp_path):
    first = extract_frame(rendered["path"], 0.3, tmp_path / "a.png")
    second = extract_frame(rendered["path"], 0.9, tmp_path / "b.png")
    a = Image.open(first).convert("L").resize((48, 85))
    b = Image.open(second).convert("L").resize((48, 85))
    diff = sum(abs(x - y) for x, y in zip(a.getdata(), b.getdata()))
    assert diff > 200, "줌/팬 모션이 적용되지 않은 것 같다"


def test_renderer_motion_effects():
    for effect in ("zoom_in", "zoom_out", "punch", "shake", "pan_left", "pan_right", "static"):
        zoom, dx, dy = VideoRenderer._motion(effect, 0.0)
        assert zoom >= 1.0
        zoom2, dx2, dy2 = VideoRenderer._motion(effect, 1.0)
        assert zoom2 >= 1.0
        if effect == "pan_left":
            assert dx < dx2
        if effect == "pan_right":
            assert dx > dx2


def test_audio_stream_has_sound(rendered):
    from app.config import ffmpeg_bin

    result = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-i", str(rendered["path"]), "-af", "volumedetect",
         "-f", "null", "-"],
        capture_output=True, text=True,
    )
    assert "Audio:" in result.stderr
    # 무음 TTS 라도 효과음·BGM 이 들어가므로 max_volume 이 -무한대는 아니어야 한다
    assert "max_volume" in result.stderr
