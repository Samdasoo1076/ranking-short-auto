"""대본(타임라인) 생성/검증 테스트."""
import json

import pytest

from app.catalog import Catalog
from app.config import EFFECTS, load_settings
from app.planner import (
    MAX_CAPTION,
    PlanError,
    Timeline,
    apply_guideline_tuning,
    build_timeline,
    clean_text,
    demo_plan,
    detect_tone,
    extract_json,
    normalize_plan,
    shorten_caption,
)


# --------------------------------------------------------------------------- #
# JSON 파싱
# --------------------------------------------------------------------------- #
def test_extract_json_plain():
    raw = '{"title": "테스트"}'
    assert extract_json(raw) == {"title": "테스트"}


def test_extract_json_with_fence_and_prose():
    raw = '좋아요, 결과입니다.\n```json\n{"title": "T", "items": []}\n```\n감사합니다.'
    assert extract_json(raw) == {"title": "T", "items": []}


def test_extract_json_trailing_comma_and_smart_quotes():
    raw = '{"title": “스마트”, "items": [1,2,],}'
    assert extract_json(raw)["title"] == "스마트"


def test_extract_json_invalid():
    with pytest.raises(PlanError):
        extract_json("JSON 이 없습니다")


# --------------------------------------------------------------------------- #
# 정규화
# --------------------------------------------------------------------------- #
def _raw_plan(ranks=5):
    items = []
    for index, rank in enumerate(range(ranks, 0, -1)):
        items.append({
            "rank": rank,
            "name": f"항목{rank}",
            "narration": f"{rank}위 나레이션입니다.",
            "caption": f"{rank}위 자막",
            "meme": "shock.png",
            "sfx": "ding.wav",
            "effect": "punch",
        })
    return {
        "title": "테스트 랭킹",
        "description": "설명",
        "hashtags": ["#shorts", "랭킹"],
        "hook": {"narration": "시작합니다", "caption": "시작", "meme": "fire.png", "sfx": "whoosh.wav"},
        "items": items,
        "outro": {"narration": "끝", "caption": "끝", "sfx": "boom.wav"},
    }


def test_normalize_basic(catalog):
    timeline = normalize_plan(_raw_plan(5), "테스트", "", catalog, 5)
    assert isinstance(timeline, Timeline)
    assert timeline.title == "테스트 랭킹"
    assert len(timeline.items) == 5
    assert [item.rank for item in timeline.items] == [5, 4, 3, 2, 1]
    assert timeline.segments[0].kind == "hook"
    assert timeline.segments[-1].kind == "outro"
    assert timeline.hashtags == ["shorts", "랭킹"]


def test_normalize_sorts_unordered_ranks(catalog):
    raw = _raw_plan(3)
    raw["items"] = [raw["items"][2], raw["items"][0], raw["items"][1]]
    timeline = normalize_plan(raw, "테스트", "", catalog, 3)
    assert [item.rank for item in timeline.items] == [3, 2, 1]
    assert timeline.items[-1].name == "항목1"


def test_normalize_korean_keys_and_alternate_names(catalog):
    raw = {
        "제목": "한글 키",
        "인트로": {"나레이션": "인트로 나레이션", "자막": "인트로"},
        "순위": [
            {"순위": 2, "나레이션": "둘", "자막": "둘", "밈": "돈"},
            {"순위": 1, "나레이션": "하나", "자막": "하나", "밈": "clap"},
        ],
        "마무리": {"나레이션": "끝", "자막": "끝"},
    }
    timeline = normalize_plan(raw, "테스트", "", catalog, 2)
    assert timeline.title == "한글 키"
    assert [item.rank for item in timeline.items] == [2, 1]
    assert timeline.items[0].meme == "money.png"


def test_normalize_bad_effect_falls_back(catalog):
    raw = _raw_plan(2)
    raw["items"][0]["effect"] = "explode"
    timeline = normalize_plan(raw, "테스트", "", catalog, 2)
    assert timeline.items[0].effect in EFFECTS
    assert timeline.items[0].effect == "zoom_in"


def test_normalize_unknown_meme_becomes_none(catalog):
    raw = _raw_plan(2)
    raw["items"][0]["meme"] = "not_in_library.gif"
    timeline = normalize_plan(raw, "테스트", "", catalog, 2)
    assert timeline.items[0].meme is None


def test_normalize_caption_limits(catalog):
    raw = _raw_plan(2)
    raw["items"][0]["caption"] = "이 자막은 아주아주 길어서 화면을 넘치게 만드는 자막입니다 진짜로"
    timeline = normalize_plan(raw, "테스트", "", catalog, 2)
    assert len(timeline.items[0].caption) <= MAX_CAPTION


def test_normalize_requires_items(catalog):
    raw = _raw_plan(1)
    raw["items"] = [raw["items"][0]]
    with pytest.raises(PlanError):
        normalize_plan(raw, "테스트", "", catalog, 1)


def test_normalize_requires_narration(catalog):
    raw = _raw_plan(2)
    raw["items"][0]["narration"] = ""
    with pytest.raises(PlanError):
        normalize_plan(raw, "테스트", "", catalog, 2)


def test_missing_hook_and_outro_are_filled(catalog):
    raw = _raw_plan(2)
    raw.pop("hook")
    raw.pop("outro")
    timeline = normalize_plan(raw, "테스트", "", catalog, 2)
    assert timeline.segments[0].kind == "hook"
    assert timeline.segments[0].narration
    assert timeline.segments[-1].kind == "outro"


# --------------------------------------------------------------------------- #
# 텍스트 유틸
# --------------------------------------------------------------------------- #
def test_shorten_caption():
    assert shorten_caption("짧은 자막.") == "짧은 자막"
    long = shorten_caption("가나다라마바사 아자차카타파하 가나다라마바사")
    assert len(long) <= MAX_CAPTION
    assert not long.endswith(",")


def test_clean_text_strips_markers():
    assert clean_text("[웃음] **진짜** 좋아요!!") == "진짜 좋아요!!"


def test_detect_tone():
    assert detect_tone("반말로 짧게, ~임체") == "casual"
    assert detect_tone("존댓말 해요체로") == "formal"
    assert detect_tone("") == "casual"


def test_apply_guideline_tuning(settings):
    faster = apply_guideline_tuning(settings, "템포 빠르게, 자막 크게")
    assert int(faster.tts_rate.strip("%+")) > int(settings.tts_rate.strip("%+"))
    assert faster.caption_size > settings.caption_size
    slower = apply_guideline_tuning(settings, "차분하게")
    assert int(slower.tts_rate.strip("%+")) < int(settings.tts_rate.strip("%+"))


# --------------------------------------------------------------------------- #
# 데모 대본 / 진입점
# --------------------------------------------------------------------------- #
def test_demo_plan_structure(catalog):
    timeline = demo_plan("가성비 무선 키보드", "반말", catalog, 5)
    assert timeline.source == "demo"
    assert timeline.title
    assert len(timeline.items) == 5
    assert [i.rank for i in timeline.items] == [5, 4, 3, 2, 1]
    assert all(seg.narration for seg in timeline.segments)
    assert all(len(seg.caption) <= MAX_CAPTION for seg in timeline.segments)
    assert all(seg.effect in EFFECTS for seg in timeline.segments)
    # 밈은 최소 절반 이상 실제 파일로 연결되어야 한다
    resolved = [seg for seg in timeline.segments if seg.meme]
    assert len(resolved) >= len(timeline.segments) // 2
    for seg in resolved:
        assert seg.meme in catalog.memes


def test_demo_plan_rank_count_and_title_dedup(catalog):
    timeline = demo_plan("가성비 무선 키보드 TOP5", "", catalog, 5)
    assert timeline.title.count("TOP") == 1
    assert len(timeline.items) == 5
    timeline3 = demo_plan("노트북", "", catalog, 3)
    assert len(timeline3.items) == 3


def test_demo_plan_tone(catalog):
    casual = demo_plan("키보드", "반말", catalog, 3)
    formal = demo_plan("키보드", "존댓말", catalog, 3)
    assert "미쳤어" in casual.items[0].narration or "달라" in casual.items[0].narration
    assert any(formal.items[-1].narration.endswith(end) or end in formal.items[-1].narration
               for end in ("습니다", "예요", "니다"))


def test_build_timeline_demo_mode(settings, catalog):
    timeline = build_timeline("테스트 주제", "", settings, catalog, mode="auto")
    assert timeline.source == "demo"
    assert timeline.notes


def test_timeline_serialises(timeline):
    data = timeline.to_dict()
    assert data["segments"]
    assert json.dumps(data, ensure_ascii=False)
    assert {"kind", "rank", "caption", "narration"} <= set(data["segments"][0])


def test_llm_prompt_includes_catalog(settings, catalog):
    from app.planner import build_prompt

    enabled = settings.copy(provider="groq", api_key="test", model="llama-3.3-70b-versatile")
    messages = build_prompt("키보드", "반말", catalog, 5)
    text = "\n".join(m["content"] for m in messages)
    assert "shock.png" in text
    assert "ding.wav" in text
    assert "rank" in text
    assert enabled.api_key == "test"  # 설정이 그대로 유지되는지
