"""환경변수 기반 설정.

모든 값은 환경변수로 덮어쓸 수 있고, 웹 UI/CLI 에서 요청 단위로 일부 값을
바꿀 수 있도록 ``dataclasses.replace`` 를 쓸 수 있게 설계했다.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

BASE_DIR = Path(os.environ.get("RSA_HOME") or Path(__file__).resolve().parent.parent)


# --------------------------------------------------------------------------- #
# LLM 프로바이더 프리셋 (모두 무료 티어로 쓸 수 있는 OpenAI 호환 엔드포인트)
# --------------------------------------------------------------------------- #
PROVIDER_PRESETS: dict[str, dict[str, object]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "key_envs": ("GROQ_API_KEY",),
        "label": "Groq (무료)",
    },
    "gemini": {
        # Gemini 는 OpenAI 호환 엔드포인트를 제공한다.
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "key_envs": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "label": "Google Gemini (무료)",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "key_envs": ("OPENROUTER_API_KEY",),
        "label": "OpenRouter (무료 모델)",
    },
}
PROVIDER_ORDER = ("groq", "gemini", "openrouter")

VOICES = {
    "ko-KR-InJoonNeural": "인준 (남성, 차분)",
    "ko-KR-SunHiNeural": "선히 (여성, 밝음)",
    "ko-KR-HyunsuMultilingualNeural": "현수 (남성, 멀티링궐)",
    "ko-KR-JiMinNeural": "지민 (여성, 또렷)",
    "ko-KR-SeoHyeonNeural": "서현 (여성, 부드러움)",
    "ko-KR-BongJinNeural": "봉진 (남성, 낮음)",
    "ko-KR-GookMinNeural": "국민 (남성, 뉴스톤)",
}

EFFECTS = (
    "zoom_in",
    "zoom_out",
    "punch",
    "shake",
    "pan_left",
    "pan_right",
    "static",
)


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(_env(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(str(_env(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes", "y", "on")


# --------------------------------------------------------------------------- #
# 외부 바이너리 탐색
# --------------------------------------------------------------------------- #
def ffmpeg_bin() -> str:
    """ffmpeg 실행 경로를 찾는다 (시스템 → imageio-ffmpeg 번들 순)."""
    env = _env("FFMPEG_BIN")
    if env:
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:  # pip 로 imageio-ffmpeg 가 있으면 정적 바이너리를 쓸 수 있다.
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - 환경 의존
        pass
    raise RuntimeError(
        "ffmpeg 를 찾을 수 없습니다. `apt-get install -y ffmpeg` 로 설치하거나 "
        "FFMPEG_BIN 환경변수로 실행 파일 경로를 지정하세요."
    )


def ffprobe_bin() -> Optional[str]:
    """ffprobe 경로 (없으면 None → ffmpeg 로 대체 측정)."""
    env = _env("FFPROBE_BIN")
    if env:
        return env
    return shutil.which("ffprobe")


def ffmpeg_available() -> bool:
    try:
        ffmpeg_bin()
        return True
    except RuntimeError:
        return False


# --------------------------------------------------------------------------- #
# 설정 객체
# --------------------------------------------------------------------------- #
@dataclass
class Settings:
    # 경로
    memes_dir: Path = BASE_DIR / "memes"
    sfx_dir: Path = BASE_DIR / "sfx"
    bgm_dir: Path = BASE_DIR / "bgm"
    output_dir: Path = BASE_DIR / "output"
    cache_dir: Path = BASE_DIR / "cache"

    # LLM
    provider: str = "demo"          # groq | gemini | openrouter | custom | demo
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    llm_temperature: float = 0.8
    llm_timeout: float = 60.0
    llm_max_retries: int = 2

    # TTS
    tts_engine: str = "edge"        # edge | silent
    tts_voice: str = "ko-KR-InJoonNeural"
    tts_rate: str = "+8%"
    tts_volume: str = "+0%"
    tts_pitch: str = "+0Hz"

    # 영상
    width: int = 1080
    height: int = 1920
    fps: int = 30
    ranks: int = 5
    crf: int = 22
    preset: str = "veryfast"
    threads: int = 2

    # 스타일
    caption_size: int = 86
    title_size: int = 50
    badge_size: int = 104
    font_path: Optional[str] = None
    brand_text: str = ""            # 비워두면 워터마크 없음

    # 오디오 믹스
    bgm_volume: float = 0.09
    sfx_volume: float = 0.6
    voice_gap: float = 0.18         # 세그먼트 사이 여백(초)
    voice_lead: float = 0.06        # 컷 시작 후 나레이션 시작 지연(초)

    def copy(self, **overrides) -> "Settings":
        return replace(self, **overrides)

    # -- 편의 ------------------------------------------------------------- #
    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def mode_label(self) -> str:
        if self.provider == "demo":
            return "데모 모드 (API 키 없음)"
        return f"{self.provider} · {self.model}"

    def ensure_dirs(self) -> None:
        for path in (self.memes_dir, self.sfx_dir, self.bgm_dir, self.output_dir, self.cache_dir):
            Path(path).mkdir(parents=True, exist_ok=True)

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "has_api_key": bool(self.api_key),
            "mode": self.mode_label,
            "tts_engine": self.tts_engine,
            "tts_voice": self.tts_voice,
            "tts_rate": self.tts_rate,
            "size": f"{self.width}x{self.height}",
            "fps": self.fps,
            "ranks": self.ranks,
            "ffmpeg": ffmpeg_available(),
            "ffmpeg_path": ffmpeg_bin() if ffmpeg_available() else None,
            "ffprobe": ffprobe_bin(),
            "memes_dir": str(self.memes_dir),
            "sfx_dir": str(self.sfx_dir),
            "output_dir": str(self.output_dir),
        }


def _resolve_provider() -> tuple[str, str, str, str]:
    """(provider, base_url, api_key, model) 결정."""
    requested = (_env("LLM_PROVIDER") or "").lower()
    generic_key = _env("LLM_API_KEY") or ""
    generic_model = _env("LLM_MODEL") or ""
    generic_base = _env("LLM_BASE_URL") or ""

    if requested in ("demo", "none", "off"):
        preset = PROVIDER_PRESETS.get("groq", {})
        return "demo", "", "", str(preset.get("model", ""))

    if requested and requested not in PROVIDER_PRESETS and requested != "custom":
        requested = "custom"

    if not requested:
        # 키가 설정된 첫 프로바이더를 자동 선택
        for name in PROVIDER_ORDER:
            preset = PROVIDER_PRESETS[name]
            for key_env in preset["key_envs"]:  # type: ignore[index]
                if _env(key_env):
                    requested = name
                    break
            if requested:
                break
        if not requested and generic_key and generic_base:
            requested = "custom"

    if not requested:
        # 키가 있는데 프로바이더를 못 정한 경우(예: GEMINI 만) 위 루프가 잡는다.
        return "demo", "", "", str(PROVIDER_PRESETS["groq"]["model"])

    if requested == "custom":
        return "custom", generic_base, generic_key, generic_model or str(PROVIDER_PRESETS["groq"]["model"])

    preset = PROVIDER_PRESETS[requested]
    key = generic_key
    if not key:
        for key_env in preset["key_envs"]:  # type: ignore[index]
            key = _env(key_env) or ""
            if key:
                break
    return requested, str(preset["base_url"]), key, generic_model or str(preset["model"])


def load_settings(**overrides) -> Settings:
    """환경변수 + 명시적 오버라이드로 Settings 생성."""
    provider, base_url, api_key, model = _resolve_provider()

    settings = Settings(
        memes_dir=Path(_env("MEMES_DIR", str(BASE_DIR / "memes"))),
        sfx_dir=Path(_env("SFX_DIR", str(BASE_DIR / "sfx"))),
        bgm_dir=Path(_env("BGM_DIR", str(BASE_DIR / "bgm"))),
        output_dir=Path(_env("OUTPUT_DIR", str(BASE_DIR / "output"))),
        cache_dir=Path(_env("CACHE_DIR", str(BASE_DIR / "cache"))),
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        llm_temperature=_env_float("LLM_TEMPERATURE", 0.8),
        llm_timeout=_env_float("LLM_TIMEOUT", 60.0),
        tts_engine=(_env("TTS_ENGINE", "edge") or "edge").lower(),
        tts_voice=_env("TTS_VOICE", "ko-KR-InJoonNeural"),
        tts_rate=_env("TTS_RATE", "+8%"),
        tts_volume=_env("TTS_VOLUME", "+0%"),
        tts_pitch=_env("TTS_PITCH", "+0Hz"),
        width=_env_int("VIDEO_WIDTH", 1080),
        height=_env_int("VIDEO_HEIGHT", 1920),
        fps=_env_int("VIDEO_FPS", 30),
        ranks=_env_int("RANKS", 5),
        crf=_env_int("VIDEO_CRF", 22),
        preset=_env("VIDEO_PRESET", "veryfast"),
        threads=_env_int("VIDEO_THREADS", 2),
        caption_size=_env_int("CAPTION_SIZE", 86),
        title_size=_env_int("TITLE_SIZE", 50),
        badge_size=_env_int("BADGE_SIZE", 104),
        font_path=_env("FONT_PATH"),
        brand_text=_env("BRAND_TEXT", "") or "",
        bgm_volume=_env_float("BGM_VOLUME", 0.09),
        sfx_volume=_env_float("SFX_VOLUME", 0.6),
        voice_gap=_env_float("VOICE_GAP", 0.18),
        voice_lead=_env_float("VOICE_LEAD", 0.06),
    )
    if overrides:
        settings = replace(settings, **{k: v for k, v in overrides.items() if v is not None})
    settings.ensure_dirs()
    return settings
