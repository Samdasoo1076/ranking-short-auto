import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.catalog import Catalog  # noqa: E402
from app.config import ffmpeg_available, load_settings  # noqa: E402


@pytest.fixture(scope="session")
def ffmpeg_ready() -> bool:
    return ffmpeg_available()


@pytest.fixture()
def settings(tmp_path):
    """테스트용 설정: 임시 폴더 + 데모 모드 + 무음 TTS + 작은 해상도."""
    config = load_settings(
        memes_dir=tmp_path / "memes",
        sfx_dir=tmp_path / "sfx",
        bgm_dir=tmp_path / "bgm",
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
    )
    return config.copy(
        provider="demo",
        api_key="",
        base_url="",
        tts_engine="silent",
        width=270,
        height=480,
        fps=8,
        ranks=3,
        crf=35,
        preset="ultrafast",
        caption_size=86,
        title_size=50,
        badge_size=104,
    )


@pytest.fixture()
def catalog(settings):
    return Catalog.load(settings)


@pytest.fixture()
def timeline(catalog):
    from app.planner import demo_plan

    return demo_plan("테스트 키보드", "반말, 빠른 템포", catalog, 3)
