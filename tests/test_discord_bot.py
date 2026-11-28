"""디스코드 봇 테스트.

실제 디스코드에 접속하지 않고 명령 파싱 · 권한 체크 · 파이프라인 호출(mock) ·
10MB 한도 대응(자동 재압축) · 메시지 흐름까지 검증한다.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import discord_bot as bot
from app.config import ffmpeg_available, ffmpeg_bin, load_settings
from app.discord_bot import RenderResult


# --------------------------------------------------------------------------- #
# 디스코드 객체 대역(fake)
# --------------------------------------------------------------------------- #
class FakeChannel:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, *args, **kwargs):
        payload = dict(kwargs)
        if args:
            payload["content"] = args[0]
        self.sent.append(payload)
        return FakeMessageHandle(payload.get("content", ""))

    @property
    def texts(self) -> list[str]:
        return [item.get("content", "") for item in self.sent]


class FakeMessageHandle:
    def __init__(self, content: str = "") -> None:
        self.content = content
        self.edits: list[str] = []

    async def edit(self, content: str | None = None, **kwargs):
        self.content = content or self.content
        self.edits.append(self.content)
        return self


def make_message(content: str, *, user_id: int = 1, is_dm: bool = True, mentions: tuple[int, ...] = ()):
    return SimpleNamespace(
        content=content,
        author=SimpleNamespace(id=user_id, bot=False),
        guild=None if is_dm else SimpleNamespace(id=42),
        channel=FakeChannel(),
        mentions=[SimpleNamespace(id=m) for m in mentions],
    )


def make_state(settings, catalog) -> bot.BotState:
    return bot.BotState(settings=settings, catalog=catalog, allowed_user_ids=set(), bot_user_id=999)


# --------------------------------------------------------------------------- #
# 명령 파싱
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text, expected",
    [
        ("!쇼츠 자취생이 공감하는 편의점 꿀조합 TOP 5", "자취생이 공감하는 편의점 꿀조합 TOP 5"),
        ("!shorts 편의점 신상 과자", "편의점 신상 과자"),
        ("!쇼츠   가성비 무선 키보드  ", "가성비 무선 키보드"),
        ("!SHORTS 대학생 노트북", "대학생 노트북"),
    ],
)
def test_parse_generate_commands(text, expected):
    command = bot.parse_command(text)
    assert command.kind == "generate"
    assert command.topic == expected


def test_parse_splits_guidelines():
    command = bot.parse_command("!쇼츠 편의점 꿀조합 | 반말, 템포 빠르게, 자막 12자")
    assert command.kind == "generate"
    assert command.topic == "편의점 꿀조합"
    assert command.guidelines == "반말, 템포 빠르게, 자막 12자"


def test_parse_splits_guidelines_with_fullwidth_bar():
    command = bot.parse_command("!shorts 아이스크림 ｜ 존댓말")
    assert (command.topic, command.guidelines) == ("아이스크림", "존댓말")


@pytest.mark.parametrize(
    "text, kind",
    [
        ("!상태", "status"),
        ("!status", "status"),
        ("!도움", "help"),
        ("!help", "help"),
        ("!도움말", "help"),
    ],
)
def test_parse_status_and_help(text, kind):
    assert bot.parse_command(text).kind == kind


def test_parse_mention_without_command_is_generate():
    command = bot.parse_command("<@999> 자취생 편의점 꿀조합", mentioned=True)
    assert command.kind == "generate"
    assert command.topic == "자취생 편의점 꿀조합"


def test_parse_dm_without_command_is_generate():
    command = bot.parse_command("2026 상반기 노트북 TOP 5", is_dm=True)
    assert command.kind == "generate"
    assert command.topic == "2026 상반기 노트북 TOP 5"


def test_parse_mention_with_status_command():
    command = bot.parse_command("<@!999> !상태", mentioned=True)
    assert command.kind == "status"


def test_parse_plain_channel_chat_is_ignored():
    assert bot.parse_command("오늘 뭐 먹지", mentioned=False, is_dm=False).kind == "ignore"


def test_parse_unknown_command():
    command = bot.parse_command("!몽고")
    assert command.kind == "unknown"
    assert command.token == "!몽고"


def test_parse_empty_is_ignored_in_channel_but_prompts_in_dm():
    assert bot.parse_command("   ", mentioned=False, is_dm=False).kind == "ignore"
    assert bot.parse_command("   ", mentioned=False, is_dm=True).kind == "empty"
    assert bot.parse_command("<@999>", mentioned=True).kind == "empty"


def test_parse_command_without_topic_asks_for_topic():
    assert bot.parse_command("!쇼츠").kind == "empty"


def test_parse_clips_absurdly_long_topic():
    command = bot.parse_command("!쇼츠 " + "가" * 900)
    assert command.kind == "generate"
    assert len(command.topic) <= bot.MAX_TOPIC_CHARS + 1


# --------------------------------------------------------------------------- #
# 권한
# --------------------------------------------------------------------------- #
def test_parse_id_list_accepts_commas_spaces_and_mentions():
    assert bot.parse_id_list("111, 222  333,<@!444>") == {111, 222, 333, 444}
    assert bot.parse_id_list("") == set()
    assert bot.parse_id_list("abc, 42") == {42}


def test_allowed_ids_empty_means_everyone():
    assert bot.is_allowed(123456, set()) is True


def test_allowed_ids_restrict_everyone_else():
    allowed = {111, 222}
    assert bot.is_allowed(111, allowed) is True
    assert bot.is_allowed(333, allowed) is False


# --------------------------------------------------------------------------- #
# 상태/도움말 문구
# --------------------------------------------------------------------------- #
def test_status_text_reports_mode_ffmpeg_and_library(settings, catalog):
    state = make_state(settings, catalog)
    text = bot.status_text(state)
    assert "demo" in text
    assert "ffmpeg" in text
    assert f"밈 {len(catalog.memes)}개" in text
    assert "전체 허용" in text
    assert "10MB" in text


def test_status_text_marks_real_ai_provider(settings, catalog):
    real = settings.copy(provider="groq", api_key="gsk_test", model="llama-3.3-70b-versatile")
    text = bot.status_text(make_state(real, catalog))
    assert "groq" in text and "llama-3.3-70b-versatile" in text


def test_help_text_lists_all_commands():
    text = bot.help_text()
    for needle in ("!쇼츠", "!shorts", "!상태", "!도움", "@멘션", "DM"):
        assert needle in text


def test_describe_source():
    assert "데모" in bot.describe_source("demo")
    assert "실제 AI" in bot.describe_source("llm:groq")
    assert "실제 AI" in bot.describe_source("llm:gemini")


def test_format_result_has_mode_duration_and_elapsed():
    result = RenderResult(
        path=Path("x.mp4"), title="편의점 꿀조합 TOP 3", source="demo",
        duration=28.9, width=1080, height=1920, size_mb=2.4, elapsed=63.2, ranks=3,
        notes=["데모 대본입니다."],
    )
    text = bot.format_result(result)
    assert "편의점 꿀조합 TOP 3" in text
    assert "데모 모드" in text
    assert "28.9초" in text
    assert "1080×1920" in text
    assert "63.2초" in text


def test_format_error_is_short_and_single_line():
    exc = ValueError("ffmpeg 를 찾을 수 없습니다.\n자세한 내용은 로그 참고 " + "x" * 500)
    text = bot.format_error(exc)
    assert text.startswith("❌ 실패했어: ValueError")
    assert "\n" not in text
    assert len(text) < 400


# --------------------------------------------------------------------------- #
# 파이프라인 호출
# --------------------------------------------------------------------------- #
def _write_fake_video(path: Path, size: int = 20_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return path


def test_generate_video_runs_pipeline(monkeypatch, settings, catalog):
    """실제 렌더 대신 render/probe 만 바꿔 파이프라인 배선을 확인한다."""
    calls: dict = {}

    def fake_render(timeline, cfg, out_path, catalog_arg=None, progress=None):
        calls["topic"] = timeline.topic
        calls["ranks"] = cfg.ranks
        if progress:
            progress(0.4, "자막 렌더")
            progress(1.0, "완료")
        _write_fake_video(Path(out_path), 30_000)
        return Path(out_path)

    def fake_probe(path):
        return {"duration": 12.5, "width": 270, "height": 480, "size": 30_000}

    monkeypatch.setattr(bot, "render", fake_render)
    monkeypatch.setattr(bot, "probe_media", fake_probe)

    stages: list[str] = []
    result = bot.generate_video("편의점 꿀조합", settings, catalog, "반말", progress=lambda r, s: stages.append(s))

    assert calls["topic"] == "편의점 꿀조합"
    assert result.path.exists() and result.path.suffix == ".mp4"
    assert result.title
    assert result.source == "demo"
    assert result.duration == 12.5
    assert (result.width, result.height) == (270, 480)
    assert result.ranks == settings.ranks
    assert stages == ["자막 렌더", "완료"]
    assert result.elapsed >= 0


def test_generate_video_propagates_failure(monkeypatch, settings, catalog):
    def boom(*args, **kwargs):
        raise RuntimeError("ffmpeg 폭발")

    monkeypatch.setattr(bot, "render", boom)
    with pytest.raises(RuntimeError, match="폭발"):
        bot.generate_video("실패 케이스", settings, catalog)


# --------------------------------------------------------------------------- #
# 10MB 한도 / 자동 재압축
# --------------------------------------------------------------------------- #
def test_prepare_upload_returns_path_when_small(tmp_path):
    path = _write_fake_video(tmp_path / "small.mp4", 1000)
    upload, note = bot.prepare_upload(path, 10 * 1024 * 1024)
    assert upload == path
    assert note == ""


def test_prepare_upload_reports_missing_file(tmp_path):
    upload, note = bot.prepare_upload(tmp_path / "nope.mp4", 1024)
    assert upload is None
    assert "찾지 못했어" in note


def test_prepare_upload_compresses_oversize(monkeypatch, tmp_path):
    source = _write_fake_video(tmp_path / "big.mp4", 5000)
    smaller = _write_fake_video(tmp_path / "big-discord.mp4", 800)
    calls: dict = {}

    def fake_compress(path, limit_bytes, out_dir=None):
        calls["src"] = path
        calls["limit"] = limit_bytes
        return smaller

    monkeypatch.setattr(bot, "compress_for_discord", fake_compress)
    upload, note = bot.prepare_upload(source, 4000, 3000)

    assert calls["src"] == source
    assert calls["limit"] == 3000
    assert upload == smaller
    assert "재압축" in note


def test_prepare_upload_explains_when_compression_fails(monkeypatch, tmp_path):
    source = _write_fake_video(tmp_path / "big.mp4", 5000)
    monkeypatch.setattr(bot, "compress_for_discord", lambda *a, **k: None)
    upload, note = bot.prepare_upload(source, 4000)
    assert upload is None
    assert "자동 재압축" in note


def test_compress_returns_none_without_ffmpeg(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "ffmpeg_available", lambda: False)
    assert bot.compress_for_discord(_write_fake_video(tmp_path / "a.mp4", 100), 1000) is None


def test_bitrate_shrinks_with_tighter_limit():
    loose = bot._bitrate_kbps(30.0, 9_500_000)
    tight = bot._bitrate_kbps(30.0, 3_000_000)
    assert loose > tight > 0
    assert bot._bitrate_kbps(30.0, 1000) >= 250


@pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg 없음")
def test_compress_for_discord_really_encodes_under_limit(tmp_path):
    """고비트레이트 원본을 만들어 실제로 한도 이하로 줄어드는지 확인한다."""
    source = tmp_path / "source.mp4"
    command = [
        ffmpeg_bin(), "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x568:rate=15:duration=3",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "0",
        "-pix_fmt", "yuv420p", str(source),
    ]
    subprocess.run(command, check=True, capture_output=True)

    limit = 200 * 1024
    compressed = bot.compress_for_discord(source, limit)
    assert compressed is not None and compressed.exists()
    assert compressed.stat().st_size <= limit
    assert compressed.stat().st_size < source.stat().st_size


# --------------------------------------------------------------------------- #
# 메시지 처리 흐름
# --------------------------------------------------------------------------- #
def _run(coro):
    return asyncio.run(coro)


def _fake_pipeline(monkeypatch, tmp_path, *, source="demo", size=20_000):
    def fake_generate(topic, settings, catalog, guidelines="", progress=None):
        if progress:
            progress(0.5, "렌더 중")
        path = _write_fake_video(tmp_path / "out.mp4", size)
        return RenderResult(
            path=path, title=f"{topic} TOP 3", source=source, duration=9.0,
            width=270, height=480, size_mb=size / 1048576, elapsed=1.5, ranks=3,
        )

    monkeypatch.setattr(bot, "generate_video", fake_generate)


def test_handle_message_status(settings, catalog):
    state = make_state(settings, catalog)
    message = make_message("!상태")
    _run(bot.handle_message(state, message))
    assert len(message.channel.sent) == 1
    assert "봇 상태" in message.channel.texts[0]


def test_handle_message_help(settings, catalog):
    state = make_state(settings, catalog)
    message = make_message("!도움")
    _run(bot.handle_message(state, message))
    assert "사용법" in message.channel.texts[0]


def test_handle_message_ignores_plain_chat_in_guild(settings, catalog):
    state = make_state(settings, catalog)
    message = make_message("좋은 아침", is_dm=False)
    _run(bot.handle_message(state, message))
    assert message.channel.sent == []


def test_handle_message_denies_unlisted_user(settings, catalog):
    state = make_state(settings, catalog)
    state.allowed_user_ids = {111}
    message = make_message("!쇼츠 편의점", user_id=222)
    _run(bot.handle_message(state, message))
    text = message.channel.texts[0]
    assert "허용된 사용자만" in text
    assert "222" in text


def test_handle_message_allows_listed_user(settings, catalog):
    state = make_state(settings, catalog)
    state.allowed_user_ids = {222}
    message = make_message("!상태", user_id=222)
    _run(bot.handle_message(state, message))
    assert "봇 상태" in message.channel.texts[0]


def test_handle_message_generate_sends_status_then_video(monkeypatch, tmp_path, settings, catalog):
    _fake_pipeline(monkeypatch, tmp_path)
    state = make_state(settings, catalog)
    message = make_message("!쇼츠 편의점 꿀조합 | 반말")

    text = _run(bot.handle_message(state, message))

    assert message.channel.sent[0]["content"].startswith("🎬 제작 시작할게!")
    assert "편의점 꿀조합" in message.channel.sent[0]["content"]
    assert "반말" in message.channel.sent[0]["content"]
    assert "file" in message.channel.sent[1]
    assert "완성" in message.channel.sent[1]["content"]
    assert "데모 모드" in message.channel.sent[1]["content"]
    assert text.startswith("✅ 완성")


def test_handle_message_generate_via_mention(monkeypatch, tmp_path, settings, catalog):
    _fake_pipeline(monkeypatch, tmp_path)
    state = make_state(settings, catalog)
    message = make_message("<@999> 자취생 꿀조합", is_dm=False, mentions=(999,))
    _run(bot.handle_message(state, message))
    assert "자취생 꿀조합" in message.channel.texts[0]


def test_handle_message_generate_via_dm(monkeypatch, tmp_path, settings, catalog):
    _fake_pipeline(monkeypatch, tmp_path)
    state = make_state(settings, catalog)
    message = make_message("대학생 노트북 TOP 5", is_dm=True)
    _run(bot.handle_message(state, message))
    assert "대학생 노트북 TOP 5" in message.channel.texts[0]


def test_handle_message_reports_render_failure_without_raising(monkeypatch, settings, catalog):
    def boom(*args, **kwargs):
        raise RuntimeError("ffmpeg 를 찾을 수 없습니다")

    monkeypatch.setattr(bot, "generate_video", boom)
    state = make_state(settings, catalog)
    message = make_message("!쇼츠 실패 케이스")

    text = _run(bot.handle_message(state, message))
    assert "❌ 실패했어" in text
    assert "ffmpeg" in text
    # 시작 메시지 + 실패 메시지
    assert len(message.channel.sent) == 2


def test_handle_message_asks_topic_when_command_has_none(settings, catalog):
    state = make_state(settings, catalog)
    message = make_message("!쇼츠")
    _run(bot.handle_message(state, message))
    assert "주제를 같이 적어" in message.channel.texts[0]


# --------------------------------------------------------------------------- #
# 기동/종료 배선
# --------------------------------------------------------------------------- #
def test_start_from_env_without_token_returns_none(monkeypatch, settings, catalog):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "   ")
    assert _run(bot.start_from_env(settings, catalog)) is None


def test_start_from_env_without_discord_module(monkeypatch, settings, catalog):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "dummy-token")
    monkeypatch.setattr(bot, "discord", None)
    assert _run(bot.start_from_env(settings, catalog)) is None


def test_bot_token_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", " abc.def ")
    assert bot.bot_token() == "abc.def"
    monkeypatch.delenv("DISCORD_BOT_TOKEN")
    assert bot.bot_token() == ""


def test_build_state_reads_allowed_ids_and_limits(monkeypatch, settings, catalog):
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "111,222")
    monkeypatch.setenv("DISCORD_MAX_UPLOAD_MB", "8")
    monkeypatch.setenv("DISCORD_TARGET_UPLOAD_MB", "7.5")
    state = bot.build_state(settings, catalog)
    assert state.allowed_user_ids == {111, 222}
    assert state.max_upload_bytes == int(8 * 1024 * 1024)
    assert state.target_upload_bytes == int(7.5 * 1024 * 1024)


def test_discord_status_for_none(monkeypatch):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    status = bot.discord_status(None)
    assert status["configured"] is False
    assert status["running"] is False


def test_discord_status_reports_dead_task(settings, catalog):
    """토큰이 잘못돼 태스크가 죽어도 상태를 정확히 알린다."""

    async def scenario():
        async def dead() -> None:
            raise RuntimeError("Improper token has been passed.")

        task = asyncio.create_task(dead())
        with pytest.raises(RuntimeError):
            await task
        client = SimpleNamespace(is_ready=lambda: False, user=None)
        handle = bot.BotHandle(client=client, state=make_state(settings, catalog), task=task)
        return bot.discord_status(handle)

    status = _run(scenario())
    assert status["configured"] is True
    assert status["running"] is False
    assert "Improper token" in status["error"]


def test_server_lifespan_skips_bot_without_token(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.server import create_app

    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    settings = load_settings(
        memes_dir=tmp_path / "memes",
        sfx_dir=tmp_path / "sfx",
        bgm_dir=tmp_path / "bgm",
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
    ).copy(provider="demo", api_key="", tts_engine="silent", ranks=3)
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.discord_bot is None
        data = client.get("/api/status").json()
        assert data["discord"]["running"] is False
        assert data["discord"]["configured"] is False
