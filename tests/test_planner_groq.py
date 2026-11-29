"""Groq 무료 티어(TPM 8,000) 429 대응 테스트 — 프롬프트/출력 토큰 절약 + 모델 폴백."""
import json

import pytest

from app import planner
from app.planner import (
    GROQ_FALLBACK_MODELS,
    PlanError,
    RateLimitError,
    _chat,
    build_prompt,
    candidate_models,
    model_extra_payload,
    output_token_budget,
    plan_with_llm,
)

RATE_LIMIT_BODY = (
    '{"error":{"message":"Request too large for model `qwen/qwen3.8-27b` on tokens per '
    'minute (TPM): Limit 8000, Requested 9123","type":"tokens","code":"rate_limit_exceeded"}}'
)


def _raw_plan(ranks=5):
    return {
        "title": "테스트 랭킹",
        "description": "설명",
        "hashtags": ["shorts"],
        "hook": {"narration": "시작합니다", "caption": "시작"},
        "items": [
            {"rank": rank, "name": f"항목{rank}", "narration": f"{rank}위 나레이션입니다.", "caption": f"{rank}위"}
            for rank in range(ranks, 0, -1)
        ],
        "outro": {"narration": "끝", "caption": "끝"},
    }


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {}, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("본문 없음")
        return self._payload


class _FakeClient:
    """호출 순서대로 정해진 응답을 돌려주고, 보낸 payload 를 기록한다."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def post(self, url, headers=None, json=None):  # noqa: A002 - httpx 와 같은 이름
        self.calls.append(json)
        if not self._responses:
            raise AssertionError("예상보다 많은 호출")
        return self._responses.pop(0)


@pytest.fixture()
def groq_settings(settings):
    return settings.copy(
        provider="groq",
        api_key="test-key",
        base_url="https://api.groq.com/openai/v1",
        model="qwen/qwen3.8-27b",
    )


def _install_client(monkeypatch, responses) -> _FakeClient:
    client = _FakeClient(responses)
    monkeypatch.setattr(planner.httpx, "Client", lambda **kwargs: client)
    return client


# --------------------------------------------------------------------------- #
# 토큰 예산
# --------------------------------------------------------------------------- #
def test_output_token_budget_is_trimmed_per_rank():
    assert output_token_budget(5) == 1300          # 450 + 5*170
    assert output_token_budget(3) == 960
    assert output_token_budget(10) == 1800         # 상한
    assert output_token_budget(0) == 1300          # 값이 없으면 5순위 기준
    assert output_token_budget(None) == 1300


def test_candidate_models_puts_configured_model_first_without_duplicates(groq_settings):
    models = candidate_models(groq_settings)
    assert models[0] == "qwen/qwen3.8-27b"
    assert models.count("qwen/qwen3.8-27b") == 1
    assert models == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]

    other = candidate_models(groq_settings.copy(model="openai/gpt-oss-20b"))
    assert other == ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"]


def test_candidate_models_single_for_non_groq(settings):
    gemini = settings.copy(provider="gemini", api_key="k", model="gemini-2.5-flash")
    assert candidate_models(gemini) == ["gemini-2.5-flash"]


# --------------------------------------------------------------------------- #
# 프롬프트 절약
# --------------------------------------------------------------------------- #
def test_prompt_schema_is_compact(settings, catalog):
    messages = build_prompt("키보드", "반말", catalog, 5)
    text = "\n".join(m["content"] for m in messages)
    # 공백 없는 JSON(separators) 으로 스키마가 들어간다.
    assert '"title":"제목(20자)"' in text
    assert '"rank":5' in text
    # 들여쓰기 스키마가 남아 있지 않다.
    assert '\n  "title"' not in text
    # 예전 프롬프트(2,300자 내외)보다 짧다.
    assert len(text) < 2000


def test_prompt_keeps_guidelines_and_catalog(settings, catalog):
    messages = build_prompt("키보드", "반말, shock 밈 써줘", catalog, 5)
    text = "\n".join(m["content"] for m in messages)
    assert "반말, shock 밈 써줘" in text
    assert "shock.png" in text
    assert "ding.wav" in text


# --------------------------------------------------------------------------- #
# 429 → 다음 모델 폴백
# --------------------------------------------------------------------------- #
def test_chat_falls_back_to_next_groq_model_on_429(monkeypatch, groq_settings, catalog):
    ok = {"choices": [{"message": {"content": json.dumps(_raw_plan(), ensure_ascii=False)}}]}
    client = _install_client(monkeypatch, [_FakeResponse(429, text=RATE_LIMIT_BODY), _FakeResponse(200, ok)])

    messages = build_prompt("키보드", "", catalog, 5)
    content = _chat(groq_settings, messages, max_tokens=1300)

    assert json.loads(content)["title"] == "테스트 랭킹"
    assert [call["model"] for call in client.calls] == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    assert all(call["max_tokens"] == 1300 for call in client.calls)


def test_chat_all_models_429_raises_rate_limit(monkeypatch, groq_settings, catalog):
    responses = [_FakeResponse(429, text=RATE_LIMIT_BODY) for _ in GROQ_FALLBACK_MODELS]
    client = _install_client(monkeypatch, responses)

    messages = build_prompt("키보드", "", catalog, 5)
    with pytest.raises(RateLimitError):
        _chat(groq_settings, messages, max_tokens=1300)

    assert [call["model"] for call in client.calls] == list(GROQ_FALLBACK_MODELS)


def test_non_groq_429_still_raises_plain_plan_error(monkeypatch, settings, catalog):
    gemini = settings.copy(provider="gemini", api_key="k", base_url="https://example.test/v1", model="gemini-2.5-flash")
    client = _install_client(monkeypatch, [_FakeResponse(429, text=RATE_LIMIT_BODY)])

    with pytest.raises(PlanError) as excinfo:
        _chat(gemini, build_prompt("키보드", "", catalog, 5), max_tokens=1300)
    assert not isinstance(excinfo.value, RateLimitError)
    assert [call["model"] for call in client.calls] == ["gemini-2.5-flash"]


def test_plan_with_llm_uses_fallback_model_end_to_end(monkeypatch, groq_settings, catalog):
    ok = {"choices": [{"message": {"content": json.dumps(_raw_plan(3), ensure_ascii=False)}}]}
    client = _install_client(monkeypatch, [_FakeResponse(429, text=RATE_LIMIT_BODY), _FakeResponse(200, ok)])

    timeline = plan_with_llm("키보드", "", catalog, groq_settings, 3)

    assert timeline.source == "llm:groq"
    assert len(timeline.items) == 3
    assert client.calls[1]["model"] == "openai/gpt-oss-20b"
    assert client.calls[0]["max_tokens"] == output_token_budget(3) == 960


def test_plan_with_llm_rate_limit_skips_json_retries(monkeypatch, groq_settings, catalog):
    responses = [_FakeResponse(429, text=RATE_LIMIT_BODY) for _ in GROQ_FALLBACK_MODELS]
    client = _install_client(monkeypatch, responses)

    with pytest.raises(PlanError):
        plan_with_llm("키보드", "", catalog, groq_settings, 5)

    # 모델 폴백만 하고, 같은 프롬프트를 다시 보내는 JSON 재시도는 하지 않는다.
    assert len(client.calls) == len(GROQ_FALLBACK_MODELS)


def test_build_timeline_reports_rate_limit_and_falls_back_to_demo(monkeypatch, groq_settings, catalog):
    responses = [_FakeResponse(429, text=RATE_LIMIT_BODY) for _ in GROQ_FALLBACK_MODELS]
    _install_client(monkeypatch, responses)

    timeline = planner.build_timeline("키보드", "반말", groq_settings, catalog)

    assert timeline.source == "demo"
    assert any("429" in note for note in timeline.notes)


# --------------------------------------------------------------------------- #
# gpt-oss reasoning_effort=low (추론 토큰이 max_tokens 를 다 먹는 문제)
# --------------------------------------------------------------------------- #
GOOD_BODY = {"choices": [{"message": {"content": json.dumps(_raw_plan(), ensure_ascii=False)}}]}
EMPTY_BODY = {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
JSON_FORMAT_400_BODY = '{"error":{"message":"failed to validate json","code":"json_validate_failed"}}'


@pytest.mark.parametrize("model", ["openai/gpt-oss-20b", "openai/gpt-oss-120b"])
def test_gpt_oss_payload_includes_reasoning_effort_low(monkeypatch, groq_settings, catalog, model):
    client = _install_client(monkeypatch, [_FakeResponse(200, GOOD_BODY)])

    content = _chat(groq_settings.copy(model=model), build_prompt("키보드", "", catalog, 5), max_tokens=1300)

    assert json.loads(content)["title"] == "테스트 랭킹"
    assert client.calls[0]["model"] == model
    assert client.calls[0]["reasoning_effort"] == "low"


def test_qwen_payload_has_no_reasoning_effort(monkeypatch, groq_settings, catalog):
    client = _install_client(monkeypatch, [_FakeResponse(200, GOOD_BODY)])

    _chat(groq_settings, build_prompt("키보드", "", catalog, 5), max_tokens=1300)

    assert "reasoning_effort" not in client.calls[0]


def test_reasoning_effort_only_for_groq_gpt_oss(settings):
    assert model_extra_payload(settings.copy(provider="groq"), "openai/gpt-oss-20b") == {"reasoning_effort": "low"}
    assert model_extra_payload(settings.copy(provider="groq"), "qwen/qwen3.8-27b") == {}
    assert model_extra_payload(settings.copy(provider="openrouter"), "openai/gpt-oss-20b") == {}
    assert model_extra_payload(settings.copy(provider="gemini"), "openai/gpt-oss-20b") == {}


def test_gpt_oss_keeps_reasoning_effort_when_json_format_is_rejected(monkeypatch, groq_settings, catalog):
    """400 json_validate_failed → response_format 뺀 재시도에도 reasoning_effort 가 남아야 한다."""
    client = _install_client(
        monkeypatch,
        [_FakeResponse(400, text=JSON_FORMAT_400_BODY), _FakeResponse(200, GOOD_BODY)],
    )

    content = _chat(
        groq_settings.copy(model="openai/gpt-oss-20b"),
        build_prompt("키보드", "", catalog, 5),
        max_tokens=1300,
    )

    assert json.loads(content)["title"] == "테스트 랭킹"
    assert len(client.calls) == 2
    assert "response_format" in client.calls[0]
    assert "response_format" not in client.calls[1]
    assert [call["reasoning_effort"] for call in client.calls] == ["low", "low"]


# --------------------------------------------------------------------------- #
# 빈 응답 → 다음 모델 폴백 (같은 모델 재시도 금지)
# --------------------------------------------------------------------------- #
def test_chat_empty_response_falls_back_to_next_model(monkeypatch, groq_settings, catalog):
    client = _install_client(monkeypatch, [_FakeResponse(200, EMPTY_BODY), _FakeResponse(200, GOOD_BODY)])

    content = _chat(groq_settings, build_prompt("키보드", "", catalog, 5), max_tokens=1300)

    assert json.loads(content)["title"] == "테스트 랭킹"
    assert [call["model"] for call in client.calls] == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    # 빈 응답이면 response_format 만 뺀 같은 모델 재시도 대신 바로 다음 모델로 간다.
    assert len(client.calls) == 2


def test_chat_whitespace_only_response_is_empty(monkeypatch, groq_settings, catalog):
    blank = {"choices": [{"message": {"content": "   \n"}}]}
    client = _install_client(monkeypatch, [_FakeResponse(200, blank), _FakeResponse(200, GOOD_BODY)])

    content = _chat(groq_settings, build_prompt("키보드", "", catalog, 5), max_tokens=1300)

    assert json.loads(content)["title"] == "테스트 랭킹"
    assert len(client.calls) == 2


def test_chat_all_empty_responses_raise_empty_plan_error(monkeypatch, groq_settings, catalog):
    responses = [_FakeResponse(200, EMPTY_BODY) for _ in GROQ_FALLBACK_MODELS]
    client = _install_client(monkeypatch, responses)

    with pytest.raises(PlanError) as excinfo:
        _chat(groq_settings, build_prompt("키보드", "", catalog, 5), max_tokens=1300)

    assert not isinstance(excinfo.value, RateLimitError)
    assert "빈 응답" in str(excinfo.value)
    # 모델 수만큼만 호출하고, 빈 응답 뒤 같은 모델을 재시도하지 않는다.
    assert [call["model"] for call in client.calls] == list(GROQ_FALLBACK_MODELS)


def test_plan_with_llm_uses_next_model_after_empty_response(monkeypatch, groq_settings, catalog):
    ok = {"choices": [{"message": {"content": json.dumps(_raw_plan(3), ensure_ascii=False)}}]}
    client = _install_client(monkeypatch, [_FakeResponse(200, EMPTY_BODY), _FakeResponse(200, ok)])

    timeline = plan_with_llm("키보드", "", catalog, groq_settings, 3)

    assert timeline.source == "llm:groq"
    assert len(timeline.items) == 3
    assert [call["model"] for call in client.calls] == ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]


def test_build_timeline_falls_back_to_demo_when_all_models_empty(monkeypatch, groq_settings, catalog):
    settings = groq_settings.copy(llm_max_retries=0)
    responses = [_FakeResponse(200, EMPTY_BODY) for _ in GROQ_FALLBACK_MODELS]
    _install_client(monkeypatch, responses)

    timeline = planner.build_timeline("키보드", "반말", settings, catalog)

    assert timeline.source == "demo"
    assert any("빈 응답" in note for note in timeline.notes)
