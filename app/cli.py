"""CLI 진입점 (cron / 서버 없이 단독 실행).

예)
    python -m app.cli --topic "편의점 신상 과자" --guidelines "반말, 빠른 템포"
    python -m app.cli --topic "가성비 무선 키보드" --ranks 5 --plan-only
    python -m app.cli --topic "..." --upload --privacy private
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from .catalog import Catalog
from .config import VOICES, load_settings
from .planner import apply_guideline_tuning, build_timeline
from .renderer import probe_media, render


def _slug(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[^\w가-힣]+", "-", text).strip("-")
    return (cleaned[:limit] or "shorts").lower()


def _progress_printer(quiet: bool):
    last = {"pct": -1}

    def progress(ratio: float, stage: str) -> None:
        if quiet:
            return
        pct = int(ratio * 100)
        if pct == last["pct"] and not stage.startswith("완료"):
            return
        last["pct"] = pct
        sys.stdout.write(f"\r[{pct:3d}%] {stage:<40}")
        sys.stdout.flush()

    return progress


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="랭킹 쇼츠 자동 편집기 — 주제 하나로 9:16 랭킹 쇼츠를 만든다.",
    )
    parser.add_argument("--topic", help="영상 주제 (예: '가성비 무선 키보드')")
    parser.add_argument("--guidelines", default="", help="편집 지침 (말투/템포/자막/밈 규칙)")
    parser.add_argument("--guidelines-file", help="편집 지침을 파일에서 읽기")
    parser.add_argument("--ranks", type=int, default=0, help="순위 개수 (기본 5)")
    parser.add_argument("--voice", default="", help="edge-tts 음성 (예: ko-KR-SunHiNeural)")
    parser.add_argument("--rate", default="", help="말 속도 (예: +12%%)")
    parser.add_argument("--out", help="출력 mp4 경로")
    parser.add_argument("--demo", action="store_true", help="API 키 없이 데모 대본 사용")
    parser.add_argument("--plan-only", action="store_true", help="대본만 출력하고 끝내기")
    parser.add_argument("--json", dest="json_path", help="타임라인 JSON 저장 경로")
    parser.add_argument("--width", type=int, default=0, help="영상 너비 (기본 1080)")
    parser.add_argument("--height", type=int, default=0, help="영상 높이 (기본 1920)")
    parser.add_argument("--fps", type=int, default=0, help="프레임레이트 (기본 30)")
    parser.add_argument("--silent-tts", action="store_true", help="TTS 없이 무음으로 렌더 (테스트용)")
    parser.add_argument("--upload", action="store_true", help="렌더 후 유튜브 업로드 (OAuth 설정 필요)")
    parser.add_argument("--privacy", default="private", choices=["private", "unlisted", "public"],
                        help="업로드 공개 범위 (기본 private)")
    parser.add_argument("--list-assets", action="store_true", help="밈/효과음 목록만 보기")
    parser.add_argument("--refresh", action="store_true", help="memes/sfx 폴더를 다시 스캔해 catalog.json 갱신")
    parser.add_argument("--list-voices", action="store_true", help="사용 가능한 음성 목록")
    parser.add_argument("--quiet", action="store_true", help="진행 로그 숨기기")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    settings = load_settings()
    if args.width:
        settings = settings.copy(width=args.width)
    if args.height:
        settings = settings.copy(height=args.height)
    if args.fps:
        settings = settings.copy(fps=args.fps)
    if args.voice:
        settings = settings.copy(tts_voice=args.voice)
    if args.rate:
        settings = settings.copy(tts_rate=args.rate)
    if args.ranks:
        settings = settings.copy(ranks=max(2, min(10, args.ranks)))
    if args.silent_tts:
        settings = settings.copy(tts_engine="silent")

    catalog = Catalog.load(settings)

    if args.refresh:
        catalog = catalog.refresh()
        print(f"카탈로그 갱신 완료: 밈 {len(catalog.memes)}개 · 효과음 {len(catalog.sfx)}개")
        print(f"  {catalog.path}")
        return 0

    if args.list_voices:
        print("사용 가능한 한국어 음성:")
        for name, label in VOICES.items():
            print(f"  {name:36s} {label}")
        return 0

    if args.list_assets:
        print(f"밈 ({len(catalog.memes)}개):")
        for name in catalog.memes:
            print(f"  - {name:24s} {', '.join(catalog.tags('memes', name))}")
        print(f"\n효과음 ({len(catalog.sfx)}개):")
        for name in catalog.sfx:
            print(f"  - {name:24s} {', '.join(catalog.tags('sfx', name))}")
        print(f"\n카탈로그: {catalog.path}")
        return 0

    if not args.topic:
        parser.error("--topic 이 필요합니다 (또는 --list-assets / --list-voices)")

    guidelines = args.guidelines
    if args.guidelines_file:
        guidelines = Path(args.guidelines_file).read_text(encoding="utf-8").strip()
    settings = apply_guideline_tuning(settings, guidelines)

    mode = "demo" if args.demo else "auto"
    timeline = build_timeline(args.topic, guidelines, settings, catalog, mode=mode)

    if args.json_path:
        Path(args.json_path).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_path).write_text(
            __import__("json").dumps(timeline.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    print(f"\n제목: {timeline.title}")
    print(f"대본: {timeline.source} / {len(timeline.segments)}컷")
    for segment in timeline.segments:
        badge = f"{segment.rank}위" if segment.kind == "item" else segment.kind
        print(f"  [{badge:>5}] {segment.caption:20s} | 밈 {segment.meme or '-':14s} | SFX {segment.sfx or '-':12s} | {segment.effect}")
    if timeline.notes:
        for note in timeline.notes:
            print(f"  · {note}")

    if args.plan_only:
        print("\n--plan-only: 렌더 생략")
        return 0

    out_path = Path(args.out) if args.out else (
        Path(settings.output_dir) / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(timeline.title)}.mp4"
    )
    started = time.time()
    print()
    render(timeline, settings, out_path, catalog, progress=_progress_printer(args.quiet))
    print()
    info = probe_media(out_path)
    print(f"완료: {out_path}")
    print(f"  {info.get('width')}x{info.get('height')} · {info.get('duration')}초 · "
          f"{info.get('size', 0) / (1024 * 1024):.1f}MB · {'오디오 있음' if info.get('has_audio') else '오디오 없음'} · "
          f"{time.time() - started:.1f}초 소요")
    meta_path = out_path.with_suffix(".json")
    if meta_path.exists():
        print(f"  타임라인 JSON: {meta_path}")

    if args.upload:
        from .youtube_uploader import upload_video

        print("\n유튜브 업로드 중…")
        result = upload_video(
            out_path,
            title=timeline.title,
            description=timeline.description,
            tags=timeline.hashtags,
            privacy=args.privacy,
        )
        print(f"  업로드 완료: {result.get('url')} (id={result.get('id')}, {args.privacy})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
