"""디스코드 봇 — 채팅으로 랭킹 쇼츠를 주문하고 MP4 로 받는다.

같은 프로세스의 FastAPI 앱과 함께 뜬다. `DISCORD_BOT_TOKEN` 이 설정돼 있으면
`app.server` 의 lifespan 이 이 모듈의 봇을 백그라운드 태스크로 기동하고, 종료할 때
같이 내린다. 토큰이 비어 있으면 웹 서버만 조용히 동작한다.

단독 실행도 가능하다::

    DISCORD_BOT_TOKEN=... python -m app.discord_bot

명령어
    ``!쇼츠 <주제> [| <편집 지침>]`` / ``!shorts ...``  영상 제작
    ``!상태`` / ``!status``                            봇·파이프라인 상태
    ``!도움`` / ``!help``                              사용법
    봇을 @멘션 하고 지침만 적거나, DM 으로 지침을 보내도 제작으로 처리한다.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .catalog import Catalog
from .config import Settings, ffmpeg_available, ffmpeg_bin, load_settings
from .planner import Timeline, apply_guideline_tuning, build_timeline
from .renderer import cleanup_old_outputs, probe_media, render
from .runtime import RENDER_LOCK

try:  # 봇을 쓰지 않는 배포(웹만)에서도 서버가 떠야 하므로 임포트 실패를 허용한다.
    import discord
except ImportError:  # pragma: no cover - requirements.txt 에 포함되어 있음
    discord = None  # type: ignore[assignment]

log = logging.getLogger("app.discord_bot")

ProgressFn = Callable[[float, str], None]

# 디스코드 일반 서버 첨부 한도는 10MB. 압축 목표는 여유를 둔 9.5MB.
DEFAULT_MAX_UPLOAD_MB = 10.0
DEFAULT_TARGET_UPLOAD_MB = 9.5
MAX_TOPIC_CHARS = 300
MAX_GUIDELINE_CHARS = 400
PROGRESS_INTERVAL = 12.0

PREFIXES = ("!", "！")
_MENTION_RE = re.compile(r"<@!?\d+>")
_MENTION_ID_RE = re.compile(r"<@!?(\d+)>")


# --------------------------------------------------------------------------- #
# 명령 파싱
# --------------------------------------------------------------------------- #
@dataclass
class Command:
    kind: str                  # generate | status | help | unknown | empty | ignore
    topic: str = ""
    guidelines: str = ""
    raw: str = ""
    token: str = ""


ALIASES = {
    "쇼츠": "generate",
    "숏츠": "generate",
    "shorts": "generate",
    "short": "generate",
    "video": "generate",
    "상태": "status",
    "status": "status",
    "도움": "help",
    "도움말": "help",
    "help": "help",
}


def strip_mentions(text: str) -> str:
    return re.sub(r"\s+", " ", _MENTION_RE.sub(" ", text or "")).strip()


def mentioned_ids(text: str) -> list[int]:
    return [int(match) for match in _MENTION_ID_RE.findall(text or "")]


def split_guidelines(body: str) -> tuple[str, str]:
    """``주제 | 지침`` 을 나눈다. 구분자가 없으면 전부 주제."""
    for separator in ("|", "｜", "\n"):
        if separator in body:
            topic, _, guidelines = body.partition(separator)
            return topic.strip(), guidelines.strip()
    return body.strip(), ""


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def parse_command(text: str, mentioned: bool = False, is_dm: bool = False) -> Command:
    """메시지 본문을 명령으로 해석한다.

    - ``!쇼츠``/``!shorts`` 접두어가 있으면 그 명령을 따른다.
    - 접두어가 없고 봇 멘션/DM 이면 본문 전체를 주제(+지침)로 본다.
    - 그 밖의 일반 채널 잡담은 ``ignore`` 로 조용히 넘긴다.
    """
    raw = text or ""
    body = strip_mentions(raw)
    if not body:
        return Command("empty" if (mentioned or is_dm) else "ignore", raw=raw)

    first, _, rest = body.partition(" ")
    token = first.strip()
    word = token.lstrip("".join(PREFIXES)).strip().lower()
    kind = ALIASES.get(word) if token[:1] in PREFIXES else None

    if kind == "generate":
        topic, guidelines = split_guidelines(rest)
        if not topic:
            return Command("empty", raw=raw, token=token)
        return Command(
            "generate",
            topic=_clip(topic, MAX_TOPIC_CHARS),
            guidelines=_clip(guidelines, MAX_GUIDELINE_CHARS),
            raw=raw,
            token=token,
        )
    if kind in ("status", "help"):
        return Command(kind, raw=raw, token=token)
    if token[:1] in PREFIXES:
        return Command("unknown", raw=raw, token=token)

    if mentioned or is_dm:
        topic, guidelines = split_guidelines(body)
        return Command(
            "generate",
            topic=_clip(topic, MAX_TOPIC_CHARS),
            guidelines=_clip(guidelines, MAX_GUIDELINE_CHARS),
            raw=raw,
            token="",
        )
    return Command("ignore", raw=raw)


# --------------------------------------------------------------------------- #
# 권한
# --------------------------------------------------------------------------- #
def parse_id_list(raw: str) -> set[int]:
    """``DISCORD_ALLOWED_USER_IDS`` 문자열 → ID 집합. 잘못된 값은 무시."""
    ids: set[int] = set()
    for token in re.split(r"[,\s]+", raw or ""):
        token = token.strip().lstrip("<@!").rstrip(">")
        if not token:
            continue
        if token.isdigit():
            ids.add(int(token))
        else:
            log.warning("DISCORD_ALLOWED_USER_IDS 에서 무시한 값: %r", token)
    return ids


def is_allowed(user_id: int, allowed: set[int]) -> bool:
    """허용 목록이 비어 있으면 전체 허용."""
    return not allowed or int(user_id) in allowed


# --------------------------------------------------------------------------- #
# 상태/안내 문구
# --------------------------------------------------------------------------- #
def describe_source(source: str) -> str:
    if source == "demo":
        return "데모 모드 (내장 예시 대본)"
    if source.startswith("llm:"):
        return f"실제 AI · {source.split(':', 1)[1]}"
    return source or "알 수 없음"


def describe_provider(settings: Settings) -> str:
    if settings.provider == "demo":
        return "demo (API 키 없음 → 데모 대본)"
    model = f" · {settings.model}" if settings.model else ""
    return f"{settings.provider}{model}"


def help_text() -> str:
    return (
        "🎬 **랭킹 쇼츠 봇 사용법**\n"
        "· `!쇼츠 <주제>` — 예: `!쇼츠 자취생이 공감하는 편의점 꿀조합 TOP 5`\n"
        "· `!쇼츠 <주제> | <편집 지침>` — 예: `!쇼츠 편의점 꿀조합 | 반말, 템포 빠르게, 자막 12자`\n"
        "· `!shorts <주제>` — 영문 명령도 똑같이 동작해\n"
        "· 봇을 **@멘션**하고 지침만 적어도 되고, **DM** 으로 보내도 돼\n"
        "· `!상태` / `!status` — AI 모드·ffmpeg·밈 개수 확인\n"
        "· `!도움` / `!help` — 이 안내\n"
        "영상은 1080×1920 세로 MP4 로 만들어서 여기 첨부해 줄게. "
        "10MB 를 넘으면 자동으로 압축해서 보내."
    )


def status_text(state: BotState) -> str:
    settings = state.settings
    catalog = state.catalog
    ffmpeg_ok = ffmpeg_available()
    limit_mb = state.max_upload_bytes / (1024 * 1024)
    target_mb = state.target_upload_bytes / (1024 * 1024)
    if ffmpeg_ok:
        ffmpeg_desc = f"인식됨 (`{_clip(ffmpeg_bin(), 80)}`)"
    else:
        ffmpeg_desc = "없음 — 렌더 불가 (ffmpeg 설치 필요)"
    allowed = "전체 허용" if not state.allowed_user_ids else f"{len(state.allowed_user_ids)}명"
    lines = [
        "🤖 **봇 상태**",
        f"· AI provider: {describe_provider(settings)}",
        f"· ffmpeg: {ffmpeg_desc}",
        f"· 밈 {len(catalog.memes)}개 · 효과음 {len(catalog.sfx)}개",
        f"· 영상 {settings.width}×{settings.height} · {settings.fps}fps · 기본 {settings.ranks}순위",
        f"· 업로드 한도 {limit_mb:.0f}MB (넘으면 {target_mb:.1f}MB 로 자동 압축)",
        f"· 허용 사용자: {allowed}",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 렌더 파이프라인 (스레드에서 실행)
# --------------------------------------------------------------------------- #
@dataclass
class RenderResult:
    path: Path
    title: str
    source: str
    duration: float
    width: int
    height: int
    size_mb: float
    elapsed: float
    ranks: int
    notes: list[str] = field(default_factory=list)


def generate_video(
    topic: str,
    settings: Settings,
    catalog: Catalog,
    guidelines: str = "",
    progress: Optional[ProgressFn] = None,
) -> RenderResult:
    """대본 생성 → 렌더 → 결과 정보. **동기 함수**이므로 스레드에서 부른다."""
    started = time.time()
    settings = apply_guideline_tuning(settings, guidelines)
    timeline: Timeline = build_timeline(topic, guidelines, settings, catalog, mode="auto")
    out_path = Path(settings.output_dir) / (
        f"discord-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.mp4"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with RENDER_LOCK:
        render(timeline, settings, out_path, catalog, progress=progress)

    info = probe_media(out_path)
    try:
        cleanup_old_outputs(Path(settings.output_dir), keep=20)
    except OSError:  # 디스크 정리는 실패해도 결과를 망치지 않는다
        log.debug("오래된 렌더 결과 정리 실패", exc_info=True)
    return RenderResult(
        path=out_path,
        title=timeline.title,
        source=timeline.source,
        duration=float(info.get("duration") or timeline.total_duration),
        width=int(info.get("width") or settings.width),
        height=int(info.get("height") or settings.height),
        size_mb=round(out_path.stat().st_size / (1024 * 1024), 2) if out_path.exists() else 0.0,
        elapsed=round(time.time() - started, 1),
        ranks=timeline.ranks,
        notes=list(timeline.notes),
    )


# --------------------------------------------------------------------------- #
# 10MB 한도 대응 (자동 재압축)
# --------------------------------------------------------------------------- #
def _bitrate_kbps(duration: float, limit_bytes: int, audio_kbps: int = 96) -> int:
    """목표 용량에서 역산한 비디오 비트레이트 (여유 8% + 오디오 몫 제외)."""
    budget_kbit = limit_bytes * 8 / 1000 * 0.92
    total_kbps = budget_kbit / max(duration, 0.5)
    return max(250, int(total_kbps - audio_kbps))


def _encode_with_bitrate(src: Path, out: Path, video_kbps: int, audio_kbps: int = 96) -> bool:
    command = [
        ffmpeg_bin(), "-y", "-loglevel", "error",
        "-i", str(src),
        "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{video_kbps}k",
        "-maxrate", f"{int(video_kbps * 1.2)}k",
        "-bufsize", f"{int(video_kbps * 2)}k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart",
        str(out),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError:
        log.warning("ffmpeg 실행 실패", exc_info=True)
        return False
    if result.returncode != 0:
        log.warning("재압축 실패: %s", (result.stderr or "").strip()[-300:])
        out.unlink(missing_ok=True)
        return False
    return out.exists()


def compress_for_discord(src: Path, limit_bytes: int, out_dir: Optional[Path] = None) -> Optional[Path]:
    """용량을 ``limit_bytes`` 이하로 줄인 사본을 만든다. 실패하면 ``None``."""
    src = Path(src)
    if not src.exists() or limit_bytes <= 0:
        return None
    if not ffmpeg_available():
        return None
    duration = float(probe_media(src).get("duration") or 0)
    if duration <= 0:
        return None

    out = Path(out_dir or src.parent) / f"{src.stem}-discord.mp4"
    video_kbps = _bitrate_kbps(duration, limit_bytes)
    for _ in range(3):
        if _encode_with_bitrate(src, out, video_kbps) and out.stat().st_size <= limit_bytes:
            return out
        video_kbps = int(video_kbps * 0.7)
        if video_kbps < 200:
            break
    out.unlink(missing_ok=True)
    return None


def prepare_upload(
    path: Path,
    max_bytes: int,
    target_bytes: Optional[int] = None,
) -> tuple[Optional[Path], str]:
    """업로드 가능한 경로를 돌려준다. (경로 또는 None, 사용자에게 덧붙일 안내)"""
    path = Path(path)
    if not path.exists():
        return None, "결과 파일을 찾지 못했어."
    size = path.stat().st_size
    if size <= max_bytes:
        return path, ""

    target = min(target_bytes or max_bytes, max_bytes)
    small = compress_for_discord(path, target)
    if small is None:
        return None, (
            f"⚠️ 용량({size / 1048576:.1f}MB)이 업로드 한도({max_bytes / 1048576:.0f}MB)를 넘고 "
            "자동 재압축도 실패했어. 웹 UI `/download` 로 받아 줘."
        )
    return small, f"📦 용량이 커서 {size / 1048576:.1f}MB → {small.stat().st_size / 1048576:.1f}MB 로 재압축했어."


# --------------------------------------------------------------------------- #
# 응답 문구
# --------------------------------------------------------------------------- #
def format_result(result: RenderResult) -> str:
    lines = [
        f"✅ 완성! **{result.title}**",
        f"· 대본: {describe_source(result.source)}",
        f"· 길이 {result.duration:.1f}초 · {result.width}×{result.height} · {result.size_mb:.1f}MB",
        f"· 소요 {result.elapsed:.1f}초 ({result.ranks}개 순위)",
    ]
    if result.notes:
        lines.append("· 참고: " + _clip(" / ".join(result.notes), 200))
    return "\n".join(lines)


def format_error(exc: BaseException) -> str:
    detail = " ".join(str(exc).split())
    head = f"❌ 실패했어: {type(exc).__name__}"
    return f"{head} — {_clip(detail, 300)}" if detail else head


def denial_text(user_id: int) -> str:
    return (
        "🔒 이 봇은 허용된 사용자만 쓸 수 있어.\n"
        f"· 너의 Discord user ID: `{user_id}` (서버 관리자에게 이 값을 알려 주면 열어 줄 수 있어)"
    )


# --------------------------------------------------------------------------- #
# 봇 상태 / 메시지 처리
# --------------------------------------------------------------------------- #
@dataclass
class BotState:
    settings: Settings
    catalog: Catalog
    allowed_user_ids: set[int] = field(default_factory=set)
    max_upload_bytes: int = int(DEFAULT_MAX_UPLOAD_MB * 1024 * 1024)
    target_upload_bytes: int = int(DEFAULT_TARGET_UPLOAD_MB * 1024 * 1024)
    bot_user_id: int = 0


@dataclass
class BotHandle:
    client: object
    state: BotState
    task: Optional[asyncio.Task] = None


def _env_total_bytes(name: str, default_mb: float) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        value = float(raw) if raw else float(default_mb)
    except ValueError:
        value = float(default_mb)
    if value <= 0:
        value = float(default_mb)
    return int(value * 1024 * 1024)


def bot_token() -> str:
    return (os.environ.get("DISCORD_BOT_TOKEN") or "").strip()


def build_state(settings: Optional[Settings] = None, catalog: Optional[Catalog] = None) -> BotState:
    settings = settings or load_settings()
    settings.ensure_dirs()
    catalog = catalog or Catalog.load(settings)
    target = _env_total_bytes("DISCORD_TARGET_UPLOAD_MB", DEFAULT_TARGET_UPLOAD_MB)
    limit = _env_total_bytes("DISCORD_MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB)
    return BotState(
        settings=settings,
        catalog=catalog,
        allowed_user_ids=parse_id_list(os.environ.get("DISCORD_ALLOWED_USER_IDS", "")),
        max_upload_bytes=limit,
        target_upload_bytes=min(target, limit),
    )


async def _progress_pump(message, box: dict, interval: float = PROGRESS_INTERVAL) -> None:
    """렌더 진행률을 상태 메시지에 주기적으로 반영한다 (스레드 → 루프 안전)."""
    if message is None or not hasattr(message, "edit"):
        return
    sent = None
    while True:
        await asyncio.sleep(interval)
        snapshot = (round(box.get("pct", 0.0) * 100), box.get("stage", ""))
        if snapshot == sent:
            continue
        sent = snapshot
        with contextlib.suppress(Exception):
            await message.edit(
                content=f"🎬 제작 중… {snapshot[0]}% · {snapshot[1]} (`{box.get('topic', '')}`)"
            )


async def handle_message(state: BotState, message) -> Optional[str]:
    """디스코드 메시지 하나를 처리한다. 반환값은 마지막으로 보낸 텍스트(테스트용)."""
    content = getattr(message, "content", "") or ""
    author = getattr(message, "author", None)
    author_id = int(getattr(author, "id", 0) or 0)
    is_dm = getattr(message, "guild", None) is None
    ids = mentioned_ids(content)
    ids += [int(getattr(m, "id", 0) or 0) for m in (getattr(message, "mentions", None) or [])]
    mentioned = state.bot_user_id != 0 and state.bot_user_id in ids
    send = message.channel.send

    command = parse_command(content, mentioned=mentioned, is_dm=is_dm)
    if command.kind == "ignore":
        return None

    if not is_allowed(author_id, state.allowed_user_ids):
        text = denial_text(author_id)
        await send(content=text)
        return text

    if command.kind == "help":
        text = help_text()
        await send(content=text)
        return text

    if command.kind == "status":
        text = status_text(state)
        await send(content=text)
        return text

    if command.kind == "unknown":
        text = f"🤔 `{_clip(command.token, 40)}` 명령은 모르겠어. `!도움` 이라고 보내 봐."
        await send(content=text)
        return text

    if command.kind == "empty":
        text = "주제를 같이 적어 줘. 예) `!쇼츠 자취생 편의점 꿀조합 TOP 5`"
        await send(content=text)
        return text

    # ---- 제작 ---------------------------------------------------------- #
    start_text = f"🎬 제작 시작할게! (`{command.topic}`)"
    if command.guidelines:
        start_text += f"\n· 지침: {_clip(command.guidelines, 120)}"
    status_message = await send(content=start_text)

    box: dict = {"pct": 0.0, "stage": "대본 생성", "topic": command.topic}

    def progress(ratio: float, stage: str) -> None:
        box["pct"] = max(float(box.get("pct", 0.0)), min(0.99, float(ratio)))
        box["stage"] = stage

    pump = asyncio.create_task(_progress_pump(status_message, box))
    try:
        result = await asyncio.to_thread(
            generate_video, command.topic, state.settings, state.catalog, command.guidelines, progress
        )
    except Exception as exc:  # noqa: BLE001 - 사용자에게 원인을 그대로 알린다
        log.exception("디스코드 렌더 실패: %s", command.topic)
        text = format_error(exc)
        await send(content=text)
        return text
    finally:
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pump

    text = format_result(result)
    upload_path, note = await asyncio.to_thread(
        prepare_upload, result.path, state.max_upload_bytes, state.target_upload_bytes
    )
    if note:
        text += "\n" + note
    if upload_path is None:
        await send(content=text)
        return text

    attachment = None
    try:
        if discord is not None:
            attachment = discord.File(str(upload_path), filename=upload_path.name)
            await send(content=text, file=attachment)
        else:  # pragma: no cover - discord 미설치 환경
            await send(content=text)
    except Exception as exc:  # noqa: BLE001 - 첨부 실패는 안내만 하고 봇은 살린다
        log.warning("첨부 업로드 실패: %s", exc)
        await send(content=f"{text}\n⚠️ 첨부 업로드 실패: {_clip(str(exc), 200)}")
    finally:
        if attachment is not None:
            with contextlib.suppress(Exception):
                attachment.close()
    return text


# --------------------------------------------------------------------------- #
# 클라이언트 / 기동·종료
# --------------------------------------------------------------------------- #
def create_client(state: BotState):
    if discord is None:  # pragma: no cover - 의존성 누락
        raise RuntimeError("discord.py 가 설치되어 있지 않습니다: pip install 'discord.py>=2.4'")

    intents = discord.Intents.default()
    intents.message_content = True  # Developer Portal 에서도 켜야 한다 (README 참고)
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        state.bot_user_id = int(getattr(client.user, "id", 0) or 0)
        log.info(
            "디스코드 봇 로그인: %s · 서버 %d개 · 허용 사용자 %s",
            client.user,
            len(client.guilds),
            "전체" if not state.allowed_user_ids else f"{len(state.allowed_user_ids)}명",
        )

    @client.event
    async def on_message(message) -> None:
        if getattr(message.author, "bot", False):
            return
        try:
            await handle_message(state, message)
        except Exception:  # noqa: BLE001 - 어떤 경우에도 봇이 죽지 않게
            log.exception("디스코드 메시지 처리 중 예외")
            with contextlib.suppress(Exception):
                await message.channel.send(content="❌ 처리 중 문제가 생겼어. 잠시 뒤 다시 시도해 줘.")

    return client


def _log_task_result(task: asyncio.Task) -> None:
    if task.cancelled():
        log.info("디스코드 봇 태스크가 취소되었습니다")
        return
    exc = task.exception()
    if exc is not None:
        log.warning("디스코드 봇 종료: %s: %s", type(exc).__name__, exc)


async def start_from_env(
    settings: Optional[Settings] = None,
    catalog: Optional[Catalog] = None,
) -> Optional[BotHandle]:
    """토큰이 있으면 봇을 백그라운드 태스크로 띄운다. 없으면 ``None``."""
    token = bot_token()
    if not token:
        log.info("DISCORD_BOT_TOKEN 이 없어 디스코드 봇은 건너뜁니다 (웹 서버만 동작)")
        return None
    if discord is None:  # pragma: no cover - 의존성 누락
        log.warning("discord.py 가 없어 디스코드 봇을 켤 수 없습니다: pip install 'discord.py>=2.4'")
        return None

    state = await asyncio.to_thread(build_state, settings, catalog)
    client = create_client(state)
    task = asyncio.create_task(client.start(token), name="discord-bot")
    task.add_done_callback(_log_task_result)
    log.info("디스코드 봇 기동 (백그라운드 태스크)")
    return BotHandle(client=client, state=state, task=task)


async def stop_bot(handle: Optional[BotHandle], timeout: float = 10.0) -> None:
    if handle is None:
        return
    with contextlib.suppress(Exception):
        await handle.client.close()
    if handle.task is not None and not handle.task.done():
        with contextlib.suppress(asyncio.TimeoutError, Exception):
            await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), timeout)
    log.info("디스코드 봇 종료 완료")


def discord_status(handle: Optional[BotHandle]) -> dict:
    """``/api/status`` 에 실어 보낼 봇 상태."""
    if handle is None:
        return {
            "configured": bool(bot_token()),
            "running": False,
            "connected": False,
            "user": None,
            "allowed_users": 0,
            "upload_limit_mb": DEFAULT_MAX_UPLOAD_MB,
            "error": None,
        }
    client = handle.client
    task = handle.task
    running = task is None or not task.done()
    ready = False
    with contextlib.suppress(Exception):
        ready = running and bool(client.is_ready())
    error = None
    if task is not None and task.done() and not task.cancelled():
        with contextlib.suppress(Exception):
            exc = task.exception()
            if exc is not None:
                error = f"{type(exc).__name__}: {exc}"
    user = getattr(client, "user", None)
    return {
        "configured": True,
        "running": running,
        "connected": ready,
        "user": str(user) if user else None,
        "allowed_users": len(handle.state.allowed_user_ids),
        "upload_limit_mb": round(handle.state.max_upload_bytes / (1024 * 1024), 1),
        "error": error,
    }


def run_bot(settings: Optional[Settings] = None) -> int:
    """단독 실행 진입점 (``python -m app.discord_bot``)."""
    token = bot_token()
    if not token:
        log.error("DISCORD_BOT_TOKEN 이 비어 있습니다. 환경변수를 설정하고 다시 실행해 주세요.")
        return 1
    if discord is None:  # pragma: no cover - 의존성 누락
        log.error("discord.py 가 없습니다: pip install 'discord.py>=2.4'")
        return 1

    state = build_state(settings)
    client = create_client(state)
    try:
        client.run(token)
    except KeyboardInterrupt:  # pragma: no cover - 수동 실행
        log.info("사용자가 봇을 종료했습니다")
    except discord.LoginFailure as exc:  # pragma: no cover - 잘못된 토큰
        log.error("디스코드 로그인 실패 — DISCORD_BOT_TOKEN 을 확인해 주세요: %s", exc)
        return 1
    except discord.PrivilegedIntentsRequired as exc:  # pragma: no cover - 포털 설정 필요
        log.error(
            "Message Content Intent 가 꺼져 있습니다. Discord Developer Portal → Bot → "
            "Privileged Gateway Intents 에서 켜 주세요: %s",
            exc,
        )
        return 1
    return 0


def main() -> int:
    logging.basicConfig(
        level=(os.environ.get("LOG_LEVEL") or "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return run_bot()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "BotHandle",
    "BotState",
    "Command",
    "RenderResult",
    "bot_token",
    "build_state",
    "compress_for_discord",
    "create_client",
    "discord_status",
    "generate_video",
    "handle_message",
    "help_text",
    "is_allowed",
    "parse_command",
    "parse_id_list",
    "prepare_upload",
    "run_bot",
    "start_from_env",
    "status_text",
    "stop_bot",
]
