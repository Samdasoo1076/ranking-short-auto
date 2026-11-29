"""대본(타임라인) 생성기.

입력: 주제(topic) + 편집 지침(guidelines) + 밈/효과음 카탈로그
출력: 렌더러가 바로 먹을 수 있는 구조화된 `Timeline`

LLM(Groq/Gemini/OpenRouter 무료 API)이 있으면 OpenAI 호환 `/chat/completions`
로 JSON 대본을 받고, 없거나 실패하면 내장 데모 생성기로 떨어진다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional

import httpx

from .catalog import Catalog
from .config import EFFECTS, Settings

MAX_CAPTION = 24
MAX_NARRATION = 220

SYSTEM_PROMPT = (
    "너는 한국어 유튜브 쇼츠 'TOP N 랭킹' 전문 대본 작가이자 편집자다. "
    "항상 JSON 객체 하나만 출력한다. 설명, 마크다운, 코드펜스, 주석을 붙이지 않는다."
)

# Groq 무료 티어는 모델마다 분당 토큰(TPM 8,000)을 따로 잡는다.
# 한 모델이 429 를 내도 같은 키로 다른 모델을 부르면 대개 통과하므로 순서대로 시도한다.
GROQ_FALLBACK_MODELS = (
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
)

# 429(TPM)는 입력+예약된 출력 토큰을 함께 센다. 출력 예약을 줄여 요청 몫을 낮춘다.
BASE_OUTPUT_TOKENS = 450
TOKENS_PER_RANK = 170
MAX_OUTPUT_TOKENS = 1800


# --------------------------------------------------------------------------- #
# 데이터 모델
# --------------------------------------------------------------------------- #
@dataclass
class Segment:
    kind: str                     # hook | item | outro
    name: str                     # 배지 아래 짧은 제목 (항목명)
    narration: str                # TTS 로 읽을 문장
    caption: str                  # 화면 자막
    rank: Optional[int] = None
    meme: Optional[str] = None    # 카탈로그 파일명 (없으면 그라데이션 배경)
    sfx: Optional[str] = None
    effect: str = "zoom_in"
    keywords: list[str] = field(default_factory=list)
    duration: float = 0.0         # 렌더 단계에서 채움
    audio_path: Optional[str] = None
    start: float = 0.0

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "rank": self.rank,
            "name": self.name,
            "narration": self.narration,
            "caption": self.caption,
            "meme": self.meme,
            "sfx": self.sfx,
            "effect": self.effect,
            "keywords": list(self.keywords),
            "duration": round(self.duration, 3),
            "start": round(self.start, 3),
            "audio_path": self.audio_path,
        }


@dataclass
class Timeline:
    topic: str
    title: str
    segments: list[Segment]
    source: str = "demo"
    ranks: int = 5
    description: str = ""
    hashtags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    total_duration: float = 0.0

    @property
    def items(self) -> list[Segment]:
        return [s for s in self.segments if s.kind == "item"]

    def to_dict(self) -> dict:
        return {
            "topic": self.topic,
            "title": self.title,
            "source": self.source,
            "ranks": self.ranks,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "notes": list(self.notes),
            "total_duration": round(self.total_duration, 3),
            "segments": [s.to_dict() for s in self.segments],
        }


class PlanError(RuntimeError):
    """대본 JSON 이 스키마를 만족하지 못할 때."""


class RateLimitError(PlanError):
    """후보 모델이 모두 분당 토큰 한도(429)에 걸렸을 때."""


def output_token_budget(ranks: int) -> int:
    """한 번의 요청이 예약하는 출력 토큰 (5순위면 1,300)."""
    try:
        count = max(1, int(ranks or 5))
    except (TypeError, ValueError):
        count = 5
    return min(MAX_OUTPUT_TOKENS, BASE_OUTPUT_TOKENS + count * TOKENS_PER_RANK)


def candidate_models(settings: Settings) -> list[str]:
    """429 시 순서대로 시도할 모델 목록. 설정된 모델이 맨 앞, 중복은 제거."""
    models = [settings.model]
    if settings.provider == "groq":
        models.extend(GROQ_FALLBACK_MODELS)
    unique: list[str] = []
    for model in models:
        name = str(model or "").strip()
        if name and name not in unique:
            unique.append(name)
    return unique


# --------------------------------------------------------------------------- #
# 유틸
# --------------------------------------------------------------------------- #
def clean_text(value: object, limit: int = MAX_NARRATION) -> str:
    text = str(value or "")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[[^\]]{0,20}\]", " ", text)          # [웃음] 같은 지문 제거
    text = text.replace("**", "").replace("__", "").replace("#", "")
    text = re.sub(r"\s+", " ", text).strip().strip('"\'“”‘’')
    if len(text) > limit:
        cut = text[:limit]
        for mark in (".", "?", "!", "요", "다"):
            index = cut.rfind(mark)
            if index > limit * 0.5:
                cut = cut[: index + len(mark)]
                break
        text = cut.strip()
    return text


def shorten_caption(text: object, limit: int = MAX_CAPTION) -> str:
    caption = clean_text(text, limit=80)
    caption = caption.rstrip(".。")
    if len(caption) <= limit:
        return caption
    cut = caption[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(",·-").strip()


def extract_json(text: str) -> dict:
    """LLM 응답에서 첫 JSON 객체를 뽑아낸다 (코드펜스/설명 섞여도)."""
    if not text:
        raise PlanError("빈 응답")
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.S)
    if fence:
        cleaned = fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        raise PlanError("JSON 객체를 찾지 못했습니다")
    candidate = cleaned[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        # 흔한 실수 보정: 뒤에 붙은 쉼표, 스마트 따옴표
        repaired = candidate.replace("“", '"').replace("”", '"')
        repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError as exc:
            raise PlanError(f"JSON 파싱 실패: {exc}") from exc


def _pick(mapping: dict, *keys, default=None):
    for key in keys:
        if isinstance(mapping, dict) and key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return default


def _as_str(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value)
    return str(value or "")


# --------------------------------------------------------------------------- #
# 정규화
# --------------------------------------------------------------------------- #
def normalize_plan(
    raw: dict,
    topic: str,
    guidelines: str,
    catalog: Catalog,
    ranks: int = 5,
    source: str = "llm",
) -> Timeline:
    """LLM 이 준 (혹은 데모가 만든) 원본 dict 를 안전한 Timeline 으로 변환."""
    if not isinstance(raw, dict):
        raise PlanError("최상위가 JSON 객체가 아닙니다")

    title = clean_text(_pick(raw, "title", "제목", "video_title", default=topic), limit=60) or topic
    description = clean_text(_pick(raw, "description", "설명", "desc", default=""), limit=400)
    hashtags_raw = _pick(raw, "hashtags", "tags", "해시태그", default=[])
    if isinstance(hashtags_raw, str):
        hashtags = [h.strip().lstrip("#") for h in re.split(r"[,\s]+", hashtags_raw) if h.strip()]
    elif isinstance(hashtags_raw, (list, tuple)):
        hashtags = [str(h).strip().lstrip("#") for h in hashtags_raw if str(h).strip()]
    else:
        hashtags = []
    hashtags = [h for h in hashtags if h][:8]

    items_raw = _pick(raw, "items", "ranking", "rankings", "list", "순위", "랭킹", "top", default=[])
    if isinstance(items_raw, dict):
        items_raw = list(items_raw.values())
    if not isinstance(items_raw, (list, tuple)):
        raise PlanError("items 가 배열이 아닙니다")
    if len(items_raw) < 2:
        raise PlanError(f"항목이 2개 미만입니다 ({len(items_raw)}개)")

    def build_segment(kind: str, entry, rank: Optional[int], fallback_name: str) -> Segment:
        if isinstance(entry, str):
            entry = {"narration": entry}
        if not isinstance(entry, dict):
            raise PlanError(f"{kind} 세그먼트 형식 오류")
        narration = clean_text(
            _pick(entry, "narration", "script", "나레이션", "대본", "line", "text", "말", default="")
        )
        if not narration:
            raise PlanError(f"{kind} 나레이션이 비었습니다")
        caption = shorten_caption(_pick(entry, "caption", "자막", "subtitle", "sub", default=narration))
        if not caption:
            caption = shorten_caption(narration)
        name = clean_text(_pick(entry, "name", "label", "제목", "항목", "title", default=fallback_name), limit=18)
        meme = catalog.resolve_meme(_pick(entry, "meme", "meme_file", "밈", "image", default=None))
        sfx = catalog.resolve_sfx(_pick(entry, "sfx", "sound", "효과음", "sfx_file", default=None))
        effect = str(_pick(entry, "effect", "효과", "motion", "transition", default="zoom_in")).strip().lower()
        if effect not in EFFECTS:
            effect = "zoom_in"
        keywords = _pick(entry, "keywords", "키워드", default=[])
        if isinstance(keywords, str):
            keywords = [k.strip() for k in re.split(r"[,\s]+", keywords) if k.strip()]
        elif not isinstance(keywords, (list, tuple)):
            keywords = []
        return Segment(
            kind=kind,
            rank=rank,
            name=name or fallback_name,
            narration=narration,
            caption=caption,
            meme=meme,
            sfx=sfx,
            effect=effect,
            keywords=[str(k)[:20] for k in keywords][:6],
        )

    segments: list[Segment] = []

    hook_raw = _pick(raw, "hook", "intro", "인트로", "오프닝", "opening", default=None)
    if hook_raw:
        segments.append(build_segment("hook", hook_raw, None, "오프닝"))
    else:
        segments.append(
            Segment(
                kind="hook",
                rank=None,
                name="오프닝",
                narration=f"{topic} TOP {ranks}, 지금 시작합니다.",
                caption=shorten_caption(f"TOP {ranks} 시작"),
                meme=catalog.resolve_meme("fire"),
                sfx=catalog.resolve_sfx("whoosh.wav"),
                effect="zoom_in",
            )
        )

    # rank 기준 내림차순(5→1). rank 가 없으면 입력 순서를 그대로 신뢰한다.
    entries: list[tuple[object, Optional[int]]] = []
    for index, entry in enumerate(items_raw):
        rank_value = None
        if isinstance(entry, dict):
            rank_value = _pick(entry, "rank", "순위", "no", "position", "number", default=None)
        try:
            rank_int = int(str(rank_value).strip().rstrip("위")) if rank_value is not None else None
        except (TypeError, ValueError):
            rank_int = None
        entries.append((entry, rank_int))

    if all(rank is not None for _, rank in entries):
        entries.sort(key=lambda pair: pair[1], reverse=True)
    # 순위 번호는 요청 개수에 맞춰 위에서부터 다시 매긴다.
    total = len(entries)
    for offset, (entry, _) in enumerate(entries):
        rank = total - offset
        segments.append(build_segment("item", entry, rank, f"{rank}위"))

    outro_raw = _pick(raw, "outro", "ending", "아웃트로", "마무리", "closing", default=None)
    if outro_raw:
        segments.append(build_segment("outro", outro_raw, None, "마무리"))
    else:
        segments.append(
            Segment(
                kind="outro",
                rank=None,
                name="마무리",
                narration="여기까지입니다. 여러분의 선택은 어떤가요?",
                caption="여러분 픽은?",
                meme=catalog.resolve_meme("clap"),
                sfx=catalog.resolve_sfx("ding.wav"),
                effect="zoom_out",
            )
        )

    timeline = Timeline(
        topic=topic,
        title=title,
        segments=segments,
        source=source,
        ranks=len(segments) - 2,
        description=description,
        hashtags=hashtags,
        notes=[],
    )
    if not timeline.description:
        timeline.description = f"{title} #shorts"
        timeline.hashtags = timeline.hashtags or ["shorts", "랭킹", "top5"]
    return timeline


# --------------------------------------------------------------------------- #
# LLM 호출
# --------------------------------------------------------------------------- #
def build_prompt(topic: str, guidelines: str, catalog: Catalog, ranks: int) -> list[dict]:
    guidelines = (guidelines or "").strip()
    if not guidelines:
        guidelines = "특별한 지침 없음. 한국어 쇼츠에서 흔히 쓰는 빠른 템포와 짧은 자막을 기본으로."
    effects = "zoom_in|zoom_out|punch|shake|pan_left|pan_right|static"
    schema = {
        "title": "제목(20자)",
        "description": "설명 1~2문장 + 해시태그",
        "hashtags": ["shorts", "랭킹"],
        "hook": {
            "narration": "인트로 1~2문장",
            "caption": "인트로 자막(8~18자)",
            "name": "인트로 제목",
            "meme": "밈 파일명 또는 null",
            "sfx": "효과음 파일명 또는 null",
            "effect": effects,
        },
        "items": [
            {
                "rank": ranks,
                "name": "항목 제목(8~14자)",
                "narration": "나레이션 1~2문장(25~55자)",
                "caption": "자막(8~18자, 마침표 없이)",
                "meme": "밈 파일명 또는 null",
                "sfx": "효과음 파일명 또는 null",
                "effect": effects,
                "keywords": ["핵심", "단어"],
            }
        ],
        "outro": {
            "narration": "마무리 1문장",
            "caption": "마무리 자막(8~18자)",
            "meme": "밈 파일명 또는 null",
            "sfx": "효과음 파일명 또는 null",
            "effect": "zoom_out",
        },
    }
    # Groq 무료 티어 TPM 8,000 을 넘지 않도록 스키마는 공백 없는 JSON 으로 넣는다.
    schema_json = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    user = f"""주제: {topic}

편집 지침(반드시 지킬 것):
{guidelines}

밈 후보(meme 은 이 파일명 중에서만):
{catalog.prompt_block("memes")}

효과음 후보(sfx 는 이 파일명 중에서만):
{catalog.prompt_block("sfx")}

규칙:
1. items 정확히 {ranks}개, rank {ranks}→1 내림차순. 1위가 가장 임팩트.
2. 전체 25~40초. 인트로는 3초 안에 시선을 잡는 한 문장.
3. caption 은 화면에 크게 뜨는 자막. 8~18자 구어체, 마침표·따옴표 없이.
4. narration 은 TTS 가 읽는다. 숫자·영문은 읽기 자연스럽게, 괄호 지문·이모지 금지.
5. 같은 밈/효과음을 연속으로 쓰지 않는다. 안 맞으면 null.
6. 편집 지침의 말투(존댓말/반말/음슴체)를 narration 과 caption 에 그대로 반영.

설명 없이 아래 형식의 JSON 객체 하나만 출력:
{schema_json}
"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def model_extra_payload(settings: Settings, model: str) -> dict:
    """모델별로 꼭 붙여야 하는 요청 필드.

    Groq 의 `openai/gpt-oss-*` 는 `reasoning` 필드에 토큰을 먼저 쓴다. 지정 없이
    두면 max_tokens(1,300)를 추론에 전부 써 버려 `finish_reason: "length"`,
    `content: ""`(빈 응답)가 돌아온다. `reasoning_effort: "low"` 를 넣으면 추론이
    몇 글자로 줄고 JSON 본문이 정상적으로 채워진다.
    """
    if settings.provider == "groq" and str(model or "").strip().startswith("openai/gpt-oss"):
        return {"reasoning_effort": "low"}
    return {}


def _chat(settings: Settings, messages: list[dict], max_tokens: Optional[int] = None) -> str:
    if not settings.api_key:
        raise PlanError("API 키가 없습니다")
    url = settings.base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json",
    }
    if settings.provider == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/ranking-shorts-auto"
        headers["X-Title"] = "ranking-shorts-auto"

    budget = max(300, int(max_tokens or output_token_budget(5)))
    models = candidate_models(settings)
    limited: list[str] = []
    last_error: Optional[Exception] = None
    with httpx.Client(timeout=settings.llm_timeout) as client:
        for model in models:
            base_payload = {
                "model": model,
                "messages": messages,
                "temperature": settings.llm_temperature,
                "max_tokens": budget,
                **model_extra_payload(settings, model),
            }
            attempts = [{**base_payload, "response_format": {"type": "json_object"}}, base_payload]
            for payload in attempts:
                try:
                    response = client.post(url, headers=headers, json=payload)
                except httpx.HTTPError as exc:
                    last_error = PlanError(f"LLM 연결 실패: {exc}")
                    continue
                if response.status_code == 429:
                    # 이 모델의 분당 토큰 한도 → 같은 요청을 다른 모델로 넘긴다.
                    limited.append(model)
                    last_error = PlanError(
                        f"LLM 오류 429 ({model}, 분당 토큰 한도): {response.text[:200]}"
                    )
                    break
                if response.status_code == 400 and "response_format" in payload:
                    last_error = PlanError(response.text[:200])
                    continue
                if response.status_code >= 400:
                    raise PlanError(
                        f"LLM 오류 {response.status_code}: {response.text[:300]}"
                    )
                try:
                    data = response.json()
                    content = data["choices"][0]["message"]["content"]
                except (KeyError, IndexError, ValueError, json.JSONDecodeError) as exc:
                    last_error = PlanError(f"응답 형식 오류: {exc}")
                    continue
                if not (content or "").strip():
                    # 추론 토큰이 예산을 다 먹은 경우 등 — 같은 모델을 같은 조건으로
                    # 다시 부르면 또 빈 응답이 온다. 다음 후보 모델로 넘긴다.
                    last_error = PlanError("빈 응답")
                    break
                return content
    if settings.provider == "groq" and limited and len(limited) == len(models):
        raise RateLimitError(
            "LLM 오류 429: 후보 모델이 모두 분당 토큰 한도에 걸렸습니다 ("
            + ", ".join(limited)
            + "). 잠시 뒤 다시 시도해 주세요."
        )
    raise last_error or PlanError("LLM 호출 실패")


def plan_with_llm(topic: str, guidelines: str, catalog: Catalog, settings: Settings, ranks: int) -> Timeline:
    messages = build_prompt(topic, guidelines, catalog, ranks)
    budget = output_token_budget(ranks)
    last_error: Optional[Exception] = None
    for attempt in range(max(0, settings.llm_max_retries) + 1):
        try:
            content = _chat(settings, messages, max_tokens=budget)
            raw = extract_json(content)
            return normalize_plan(raw, topic, guidelines, catalog, ranks, source=f"llm:{settings.provider}")
        except RateLimitError as exc:
            # 같은 프롬프트를 곧바로 다시 보내면 한도만 더 잡아먹는다 → 바로 데모 폴백으로 알린다.
            raise PlanError(f"LLM 대본 생성 실패: {exc}") from exc
        except PlanError as exc:
            last_error = exc
            # 두 번째 시도부터는 오류를 알려주고 다시 요청
            messages = messages + [
                {"role": "user", "content": f"방금 응답이 스키마를 만족하지 못했다 ({exc}). 설명 없이 JSON 객체만 다시 출력해."}
            ]
    raise PlanError(f"LLM 대본 생성 실패: {last_error}")


# --------------------------------------------------------------------------- #
# 데모 생성기 (API 키 없이도 동작)
# --------------------------------------------------------------------------- #
STYLE_HINTS = {
    "casual": ("반말", "임체", "음슴", "~임", "친근", "캐주얼"),
    "formal": ("존댓말", "해요체", "~요", "정중"),
}


def detect_tone(guidelines: str) -> str:
    text = guidelines or ""
    for tone, hints in STYLE_HINTS.items():
        if any(hint in text for hint in hints):
            return tone
    return "casual"


def apply_guideline_tuning(settings: Settings, guidelines: str) -> Settings:
    """편집 지침에서 말투/템포/자막 크기 힌트를 뽑아 설정에 반영."""
    text = guidelines or ""
    rate = settings.tts_rate
    caption_size = settings.caption_size
    if any(h in text for h in ("빠르", "템포", "속도감", "빨리", "숏폼")):
        rate = "+16%"
    if any(h in text for h in ("느리", "차분", "여유")):
        rate = "+2%"
    if any(h in text for h in ("자막 크게", "큰 자막", "자막을 크게")):
        caption_size = min(120, caption_size + 14)
    if any(h in text for h in ("자막 작게", "작은 자막")):
        caption_size = max(56, caption_size - 14)
    return settings.copy(tts_rate=rate, caption_size=caption_size)


DEMO_ITEMS = [
    {
        "name": "가성비 미쳤음",
        "caption": "가격이 말이 안 됨",
        "casual": "{topic} 가성비 진짜 미쳤어. 이 가격이면 그냥 사야 돼.",
        "formal": "{topic} 가성비가 정말 좋아요. 이 가격이면 고민할 이유가 없습니다.",
        "meme": "돈",
        "sfx": "ding.wav",
        "effect": "zoom_in",
    },
    {
        "name": "디자인 실화",
        "caption": "비주얼부터 다름",
        "casual": "디자인은 딱 봐도 달라. 사진만 봐도 느낌 옴.",
        "formal": "디자인이 한눈에 다릅니다. 사진만 봐도 느낌이 와요.",
        "meme": "충격",
        "sfx": "pop.wav",
        "effect": "punch",
    },
    {
        "name": "성능 반전",
        "caption": "스펙 보면 놀람",
        "casual": "스펙 보면 솔직히 놀라. 이 정도면 상위권 감이야.",
        "formal": "스펙을 보면 솔직히 놀랍니다. 이 정도면 상위권이에요.",
        "meme": "불",
        "sfx": "whoosh.wav",
        "effect": "pan_right",
    },
    {
        "name": "실사용 후기",
        "caption": "써보니 이럼",
        "casual": "실제로 써보면 느낌이 또 달라. 손이 계속 가.",
        "formal": "실제로 써보면 느낌이 또 다릅니다. 손이 계속 가요.",
        "meme": "성공",
        "sfx": "pop.wav",
        "effect": "zoom_out",
    },
    {
        "name": "호불호 갈림",
        "caption": "이건 취향 탓",
        "casual": "호불호 갈릴 수 있어. 근데 나는 좋았어.",
        "formal": "호불호가 갈릴 수 있어요. 그래도 저는 좋았습니다.",
        "meme": "???",
        "sfx": "boom.wav",
        "effect": "shake",
    },
    {
        "name": "인생 아이템",
        "caption": "안 사면 후회함",
        "casual": "결론은 이거야. 안 사면 후회해.",
        "formal": "결론은 이겁니다. 안 사면 후회하실 거예요.",
        "meme": "짝짝짝",
        "sfx": "ding.wav",
        "effect": "punch",
    },
]


def demo_plan(topic: str, guidelines: str, catalog: Catalog, ranks: int = 5, note: str = "") -> Timeline:
    """API 키 없이 만드는 예시 대본. 라이브러리 태그로 밈을 골라낸다."""
    topic = (topic or "오늘의 추천").strip()
    base_topic = re.sub(r"\s*top\s*\d+\s*$", "", topic, flags=re.I).strip() or topic
    tone = detect_tone(guidelines)
    ranks = max(2, min(10, int(ranks or 5)))

    if ranks <= len(DEMO_ITEMS):
        chosen = DEMO_ITEMS[: ranks - 1] + [DEMO_ITEMS[-1]]
    else:
        chosen = (DEMO_ITEMS * 3)[: ranks - 1] + [DEMO_ITEMS[-1]]
    # 1위가 항상 마지막(가장 임팩트)이 되도록 배치
    chosen = chosen[:ranks]

    hook_narration = (
        f"지금부터 {base_topic} TOP {ranks} 뽑아볼게."
        if tone == "casual"
        else f"지금부터 {base_topic} TOP {ranks}를 뽑아보겠습니다."
    )
    outro_narration = (
        f"여기까지 {base_topic} TOP {ranks}였어. 너 픽은 뭐야?"
        if tone == "casual"
        else f"여기까지 {base_topic} TOP {ranks}였습니다. 여러분의 선택은 어떤가요?"
    )

    raw = {
        "title": topic if "top" in topic.lower() else f"{base_topic} TOP {ranks}",
        "description": f"{base_topic} TOP {ranks} 정리. #shorts #랭킹 #top{ranks}",
        "hashtags": ["shorts", "랭킹", f"top{ranks}"],
        "hook": {
            "narration": hook_narration,
            "caption": f"TOP {ranks} 시작",
            "name": "오프닝",
            "meme": "불",
            "sfx": "whoosh.wav",
            "effect": "zoom_in",
        },
        "items": [
            {
                "rank": ranks - index,
                "name": item["name"],
                "narration": item[tone].format(topic=base_topic),
                "caption": item["caption"],
                "meme": item["meme"],
                "sfx": item["sfx"],
                "effect": item["effect"],
                "keywords": [item["name"]],
            }
            for index, item in enumerate(chosen)
        ],
        "outro": {
            "narration": outro_narration,
            "caption": "너 픽은?",
            "name": "마무리",
            "meme": "짝짝짝",
            "sfx": "ding.wav",
            "effect": "zoom_out",
        },
    }
    timeline = normalize_plan(raw, topic, guidelines, catalog, ranks, source="demo")
    if note:
        timeline.notes.append(note)
    timeline.notes.append("데모 대본입니다. API 키를 넣으면 주제에 맞는 실제 대본이 생성됩니다.")
    return timeline


# --------------------------------------------------------------------------- #
# 진입점
# --------------------------------------------------------------------------- #
def build_timeline(
    topic: str,
    guidelines: str = "",
    settings: Optional[Settings] = None,
    catalog: Optional[Catalog] = None,
    mode: str = "auto",
) -> Timeline:
    """mode: auto | demo | llm"""
    from .config import load_settings

    settings = settings or load_settings()
    catalog = catalog or Catalog.load(settings)
    ranks = settings.ranks

    if mode == "demo" or settings.provider == "demo" or not settings.api_key:
        note = ""
        if mode != "demo" and settings.provider != "demo" and not settings.api_key:
            note = "API 키가 설정되지 않아 데모 대본으로 생성했습니다."
        return demo_plan(topic, guidelines, catalog, ranks, note=note)

    try:
        return plan_with_llm(topic, guidelines, catalog, settings, ranks)
    except PlanError as exc:
        timeline = demo_plan(topic, guidelines, catalog, ranks)
        timeline.notes.append(f"LLM 대본 생성 실패({exc}) → 데모 대본으로 대체했습니다.")
        return timeline
