"""카탈로그(밈/효과음 라이브러리) 테스트."""
import json
from pathlib import Path

from app.catalog import CATALOG_FILENAME, Catalog, infer_tags
from app.config import load_settings


def test_sample_assets_generated(catalog, settings):
    assert len(catalog.memes) >= 5, "샘플 밈 5개 이상이 생성되어야 한다"
    for name in ("shock.png", "money.png", "clap.png", "question.png", "fire.png"):
        assert name in catalog.memes
        assert (Path(settings.memes_dir) / name).exists()
    assert {"ding.wav", "whoosh.wav", "boom.wav"}.issubset(set(catalog.sfx))
    assert (Path(settings.bgm_dir) / "loop.wav").exists()


def test_catalog_file_written(catalog):
    path = catalog.path
    assert path.name == CATALOG_FILENAME
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert "shock.png" in data["memes"]
    assert data["memes"]["shock.png"]["tags"]
    assert "ding.wav" in data["sfx"]


def test_tags_and_descriptions(catalog):
    tags = catalog.tags("memes", "money.png")
    assert "돈" in tags or "가성비" in tags
    assert catalog.desc("memes", "money.png")
    prompt = catalog.prompt_block("memes")
    assert "shock.png" in prompt and "태그:" in prompt


def test_resolution_variants(catalog):
    # 정확한 파일명
    assert catalog.resolve_meme("shock.png") == "shock.png"
    # 확장자 없이
    assert catalog.resolve_meme("shock") == "shock.png"
    # 태그로
    assert catalog.resolve_meme("돈") == "money.png"
    assert catalog.resolve_meme("짝짝짝") == "clap.png"
    # 경로가 섞여 들어와도 파일명만 사용
    assert catalog.resolve_meme("images/fire.png") == "fire.png"
    # 없는 값
    assert catalog.resolve_meme("존재하지않는밈.png") is None
    assert catalog.resolve_meme(None) is None
    assert catalog.resolve_sfx("ding.wav") == "ding.wav"
    assert catalog.resolve_sfx("종소리") is None or catalog.resolve_sfx("종소리") == "ding.wav"


def test_infer_tags():
    tags = infer_tags("my_cool-meme 01.png")
    assert "my_cool-meme 01" in tags
    assert "cool" in tags


def test_add_update_remove(catalog, settings):
    new_file = Path(settings.memes_dir) / "keyboard_asmr.png"
    new_file.write_bytes((Path(settings.memes_dir) / "shock.png").read_bytes())

    refreshed = Catalog.load(settings)
    assert "keyboard_asmr.png" in refreshed.memes
    assert "keyboard" in refreshed.tags("memes", "keyboard_asmr.png")

    refreshed.update_meta("memes", "keyboard_asmr.png", tags=["키보드", "타건"], desc="타건음 밈")
    assert refreshed.tags("memes", "keyboard_asmr.png") == ["키보드", "타건"]

    saved = json.loads(refreshed.path.read_text(encoding="utf-8"))
    assert saved["memes"]["keyboard_asmr.png"]["desc"] == "타건음 밈"

    assert refreshed.remove_file("memes", "keyboard_asmr.png") is True
    assert not new_file.exists()
    assert "keyboard_asmr.png" not in refreshed.memes


def test_stats_shape(catalog):
    stats = catalog.stats()
    assert stats["memes"] >= 5
    assert len(stats["meme_files"]) == stats["memes"]
    assert all({"name", "tags", "desc"} <= set(item) for item in stats["meme_files"])


def test_broken_catalog_recovers(tmp_path):
    settings = load_settings(
        memes_dir=tmp_path / "memes",
        sfx_dir=tmp_path / "sfx",
        bgm_dir=tmp_path / "bgm",
        output_dir=tmp_path / "out",
        cache_dir=tmp_path / "cache",
    )
    settings.memes_dir.mkdir(parents=True, exist_ok=True)
    (settings.memes_dir.parent / CATALOG_FILENAME).write_text("{ broken json", encoding="utf-8")
    catalog = Catalog.load(settings)
    assert catalog.memes, "깨진 카탈로그는 백업 후 재생성되어야 한다"
    assert (settings.memes_dir.parent / "catalog.json.bak").exists()
