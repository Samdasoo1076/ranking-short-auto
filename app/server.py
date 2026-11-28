"""FastAPI 웹 UI + REST API.

실행:
    uvicorn app.server:app --host 0.0.0.0 --port 8000

브라우저에서 주제·지침을 넣고 [영상 생성]을 누르면, 대본 생성 → TTS → 렌더 →
미리보기/다운로드까지 한 화면에서 처리된다. 렌더는 스레드에서 돌고 진행률은
`/api/jobs/{id}` 폴링으로 확인한다.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .catalog import AUDIO_EXTS, IMAGE_EXTS, Catalog
from .config import PROVIDER_PRESETS, VOICES, Settings, load_settings
from .planner import PlanError, apply_guideline_tuning, build_timeline, demo_plan
from .renderer import cleanup_old_outputs, probe_media, render
from .runtime import RENDER_LOCK as _RENDER_LOCK

INDEX_PATH = Path(__file__).parent / "index.html"
MAX_UPLOAD_BYTES = 40 * 1024 * 1024
_JOB_LOCK = threading.Lock()

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# 작업(Job) 관리
# --------------------------------------------------------------------------- #
@dataclass
class Job:
    id: str
    topic: str
    status: str = "queued"          # queued | running | done | error
    progress: float = 0.0
    stage: str = "대기 중"
    output: Optional[str] = None
    error: Optional[str] = None
    title: str = ""
    source: str = ""
    duration: float = 0.0
    width: int = 0
    height: int = 0
    size_mb: float = 0.0
    timeline: Optional[dict] = None
    created: float = field(default_factory=time.time)
    finished: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "topic": self.topic,
            "status": self.status,
            "progress": round(self.progress, 4),
            "stage": self.stage,
            "output": self.output,
            "error": self.error,
            "title": self.title,
            "source": self.source,
            "duration": round(self.duration, 2),
            "width": self.width,
            "height": self.height,
            "size_mb": round(self.size_mb, 2),
            "timeline": self.timeline,
            "created": self.created,
            "finished": self.finished,
        }


JOBS: dict[str, Job] = {}


def _new_job(topic: str) -> Job:
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    job = Job(id=job_id, topic=topic)
    with _JOB_LOCK:
        JOBS[job_id] = job
        # 오래된 작업 기록 정리
        if len(JOBS) > 60:
            for stale in sorted(JOBS.values(), key=lambda j: j.created)[: len(JOBS) - 60]:
                JOBS.pop(stale.id, None)
    return job


# --------------------------------------------------------------------------- #
# 요청별 설정
# --------------------------------------------------------------------------- #
def _request_settings(
    base: Settings,
    provider: str = "auto",
    model: str = "",
    api_key: str = "",
    voice: str = "",
    rate: str = "",
    ranks: Optional[int] = None,
) -> Settings:
    overrides: dict = {}
    if voice:
        overrides["tts_voice"] = voice
    if rate:
        overrides["tts_rate"] = rate
    if ranks:
        overrides["ranks"] = max(2, min(10, int(ranks)))

    provider = (provider or "auto").lower()
    if provider == "demo":
        overrides.update(provider="demo", api_key="", base_url="")
    elif provider in PROVIDER_PRESETS:
        preset = PROVIDER_PRESETS[provider]
        key = api_key or base.api_key
        if not key:
            for key_env in preset["key_envs"]:  # type: ignore[index]
                key = os.environ.get(key_env, "")
                if key:
                    break
        overrides.update(
            provider=provider if key else "demo",
            base_url=str(preset["base_url"]),
            api_key=key,
            model=model or str(preset["model"]),
        )
    elif provider == "auto":
        if api_key:
            overrides["api_key"] = api_key
        if model:
            overrides["model"] = model
    return base.copy(**overrides)


def _safe_name(filename: str) -> str:
    name = Path(filename or "file").name
    name = re.sub(r"[^\w가-힣.\-() ]+", "_", name).strip() or "file"
    return name[:80]


# --------------------------------------------------------------------------- #
# 앱 팩토리
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def _lifespan(app: FastAPI):
    """앱 수명주기 — DISCORD_BOT_TOKEN 이 있으면 디스코드 봇도 함께 띄운다."""
    from .discord_bot import start_from_env, stop_bot

    handle = None
    try:
        handle = await start_from_env(app.state.settings, app.state.catalog)
    except Exception:  # noqa: BLE001 - 봇 오류로 웹 서버가 죽으면 안 된다
        log.warning("디스코드 봇 기동 실패 — 웹 서버만 계속합니다", exc_info=True)
    app.state.discord_bot = handle
    try:
        yield
    finally:
        await stop_bot(handle)
        app.state.discord_bot = None


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    base_settings = settings or load_settings()
    base_settings.ensure_dirs()

    app = FastAPI(title="랭킹 쇼츠 자동 편집기", version=__version__, lifespan=_lifespan)
    app.state.settings = base_settings
    app.state.catalog = Catalog.load(base_settings)

    Path(base_settings.memes_dir).mkdir(parents=True, exist_ok=True)
    Path(base_settings.sfx_dir).mkdir(parents=True, exist_ok=True)
    app.mount("/files/memes", StaticFiles(directory=str(base_settings.memes_dir)), name="memes")
    app.mount("/files/sfx", StaticFiles(directory=str(base_settings.sfx_dir)), name="sfx")

    # -------------------------------------------------------------- #
    # 페이지
    # -------------------------------------------------------------- #
    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        if INDEX_PATH.exists():
            return INDEX_PATH.read_text(encoding="utf-8")
        return "<h1>랭킹 쇼츠 자동 편집기</h1><p>app/index.html 이 없습니다.</p>"

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    # -------------------------------------------------------------- #
    # 상태/라이브러리
    # -------------------------------------------------------------- #
    @app.get("/api/status")
    def status() -> dict:
        settings: Settings = app.state.settings
        catalog: Catalog = app.state.catalog
        data = settings.describe()
        data["voices"] = dict(VOICES)
        data["catalog"] = catalog.stats()
        data["version"] = __version__
        data["providers"] = {k: v["label"] for k, v in PROVIDER_PRESETS.items()}
        from .discord_bot import discord_status

        data["discord"] = discord_status(getattr(app.state, "discord_bot", None))
        return data

    @app.get("/api/library")
    def library() -> dict:
        return app.state.catalog.stats()

    @app.post("/api/library/refresh")
    def library_refresh() -> dict:
        app.state.catalog = app.state.catalog.refresh()
        return app.state.catalog.stats()

    @app.post("/api/library/upload")
    async def library_upload(
        kind: str = Form("memes"),
        tags: str = Form(""),
        files: list[UploadFile] = File(default=[]),
    ) -> dict:
        if kind not in ("memes", "sfx"):
            raise HTTPException(400, "kind 는 memes 또는 sfx 여야 합니다")
        allowed = IMAGE_EXTS if kind == "memes" else AUDIO_EXTS
        directory = Path(app.state.settings.memes_dir if kind == "memes" else app.state.settings.sfx_dir)
        directory.mkdir(parents=True, exist_ok=True)
        tag_list = [t.strip() for t in re.split(r"[,\s]+", tags or "") if t.strip()]

        saved = []
        for upload in files:
            name = _safe_name(upload.filename or "")
            suffix = Path(name).suffix.lower()
            if suffix not in allowed:
                raise HTTPException(400, f"{name}: 지원하지 않는 형식입니다 ({', '.join(sorted(allowed))})")
            target = directory / name
            if target.exists():
                stem = Path(name).stem
                target = directory / f"{stem}-{secrets.token_hex(2)}{suffix}"
            size = 0
            with open(target, "wb") as handle:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        handle.close()
                        target.unlink(missing_ok=True)
                        raise HTTPException(413, f"{name}: 파일이 너무 큽니다 (최대 40MB)")
                    handle.write(chunk)
            app.state.catalog.add_file(kind, target.name, tags=tag_list or None)
            saved.append(target.name)
        app.state.catalog = app.state.catalog.refresh()
        return {"saved": saved, "catalog": app.state.catalog.stats()}

    @app.delete("/api/library/{kind}/{name}")
    def library_delete(kind: str, name: str) -> dict:
        if kind not in ("memes", "sfx"):
            raise HTTPException(400, "kind 는 memes 또는 sfx 여야 합니다")
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            raise HTTPException(400, "잘못된 파일명")
        removed = app.state.catalog.remove_file(kind, name, delete=True)
        if not removed:
            raise HTTPException(404, "파일을 찾을 수 없습니다")
        app.state.catalog = app.state.catalog.refresh()
        return {"removed": name, "catalog": app.state.catalog.stats()}

    # -------------------------------------------------------------- #
    # 대본 / 렌더
    # -------------------------------------------------------------- #
    @app.post("/api/plan")
    def plan(
        topic: str = Form(...),
        guidelines: str = Form(""),
        ranks: int = Form(0),
        voice: str = Form(""),
        rate: str = Form(""),
        provider: str = Form("auto"),
        model: str = Form(""),
        api_key: str = Form(""),
    ) -> dict:
        if not topic.strip():
            raise HTTPException(400, "주제를 입력해 주세요")
        settings = _request_settings(app.state.settings, provider, model, api_key, voice, rate, ranks or None)
        settings = apply_guideline_tuning(settings, guidelines)
        catalog: Catalog = app.state.catalog
        timeline = build_timeline(topic.strip(), guidelines, settings, catalog, mode="auto")
        # 대본 단계에서 예상 길이 계산 (TTS 없이 근사)
        from .tts import estimate_duration

        for segment in timeline.segments:
            segment.duration = max(0.9, estimate_duration(segment.narration, settings.tts_rate) + settings.voice_gap)
        timeline.total_duration = sum(s.duration for s in timeline.segments)
        return timeline.to_dict()

    @app.post("/api/generate")
    def generate(
        topic: str = Form(...),
        guidelines: str = Form(""),
        ranks: int = Form(0),
        voice: str = Form(""),
        rate: str = Form(""),
        provider: str = Form("auto"),
        model: str = Form(""),
        api_key: str = Form(""),
    ) -> dict:
        if not topic.strip():
            raise HTTPException(400, "주제를 입력해 주세요")
        settings = _request_settings(app.state.settings, provider, model, api_key, voice, rate, ranks or None)
        settings = apply_guideline_tuning(settings, guidelines)
        job = _new_job(topic.strip())

        def worker() -> None:
            with _RENDER_LOCK:
                job.status = "running"
                job.stage = "대본 생성"
                job.progress = 0.02
                try:
                    catalog = Catalog.load(settings)
                    timeline = build_timeline(topic.strip(), guidelines, settings, catalog, mode="auto")
                    job.timeline = timeline.to_dict()
                    job.title = timeline.title
                    job.source = timeline.source
                    out_path = Path(settings.output_dir) / f"{job.id}.mp4"

                    def progress(ratio: float, stage: str) -> None:
                        job.progress = min(0.99, max(job.progress, ratio))
                        job.stage = stage
                        if timeline.notes:
                            job.timeline = timeline.to_dict()

                    render(timeline, settings, out_path, catalog, progress=progress)
                    info = probe_media(out_path)
                    job.output = str(out_path)
                    job.duration = float(info.get("duration") or timeline.total_duration)
                    job.width = int(info.get("width") or settings.width)
                    job.height = int(info.get("height") or settings.height)
                    job.size_mb = round(info.get("size", 0) / (1024 * 1024), 2)
                    job.timeline = timeline.to_dict()
                    job.progress = 1.0
                    job.stage = "완료"
                    job.status = "done"
                    cleanup_old_outputs(Path(settings.output_dir), keep=20)
                except (PlanError, Exception) as exc:  # noqa: BLE001 - 사용자에게 그대로 보여준다
                    job.status = "error"
                    job.stage = "실패"
                    job.error = f"{type(exc).__name__}: {exc}"
                finally:
                    job.finished = time.time()

        threading.Thread(target=worker, name=f"render-{job.id}", daemon=True).start()
        return {"job_id": job.id}

    @app.get("/api/jobs")
    def jobs() -> list[dict]:
        with _JOB_LOCK:
            items = sorted(JOBS.values(), key=lambda j: j.created, reverse=True)[:20]
        return [j.to_dict() for j in items]

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: str) -> dict:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "작업을 찾을 수 없습니다")
        return job.to_dict()

    # -------------------------------------------------------------- #
    # 파일 제공
    # -------------------------------------------------------------- #
    @app.get("/media/{filename}")
    def media(filename: str):
        if "/" in filename or "\\" in filename or filename.startswith("."):
            raise HTTPException(400, "잘못된 경로")
        path = Path(app.state.settings.output_dir) / filename
        if not path.exists():
            raise HTTPException(404, "파일이 없습니다")
        media_type = "video/mp4" if path.suffix == ".mp4" else "application/json"
        return FileResponse(str(path), media_type=media_type)

    @app.get("/download/{job_id}")
    def download(job_id: str):
        job = JOBS.get(job_id)
        if not job or not job.output or not Path(job.output).exists():
            raise HTTPException(404, "렌더 결과가 없습니다")
        return FileResponse(str(job.output), media_type="video/mp4", filename=f"{job_id}.mp4")

    @app.get("/api/demo-plan")
    def demo(topic: str = "가성비 무선 키보드", guidelines: str = "반말, 빠른 템포") -> dict:
        catalog = app.state.catalog
        timeline = demo_plan(topic, guidelines, catalog, 5)
        return timeline.to_dict()

    app.state.jobs = JOBS
    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.server:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=False)
