"""유튜브 업로드 (선택 기능).

기본 의존성에는 포함하지 않는다(무료 서버 디스크/메모리 절약). 필요할 때:
    pip install -r requirements-youtube.txt

최초 1회 OAuth 인증:
    python -m app.youtube_uploader --auth

준비물
------
1. Google Cloud Console → 프로젝트 생성 → YouTube Data API v3 사용 설정
2. OAuth 동의 화면(외부/테스트) 구성 → 범위에 `youtube.upload` 추가
3. OAuth 클라이언트 ID(데스크톱 앱) 생성 → JSON 다운로드 → `client_secret.json` 로 저장
4. `python -m app.youtube_uploader --auth` → 브라우저 인증 → `token.json` 생성

주의: 업로드 기본값은 `private`(비공개)다. 쇼츠는 세로 9:16·60초 이하이면 자동 인식되고,
설명에 `#Shorts` 를 넣으면 확실하다.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from .config import BASE_DIR

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
DEFAULT_CATEGORY = "22"  # People & Blogs


def client_secret_path() -> Path:
    return Path(__import__("os").environ.get("YT_CLIENT_SECRET", BASE_DIR / "client_secret.json"))


def token_path() -> Path:
    return Path(__import__("os").environ.get("YT_TOKEN", BASE_DIR / "token.json"))


def _require_google_libs():
    try:
        from google.auth.transport.requests import Request  # noqa: F401
        from google.oauth2.credentials import Credentials  # noqa: F401
        from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: F401
        from googleapiclient.discovery import build  # noqa: F401
        from googleapiclient.http import MediaFileUpload  # noqa: F401
    except ImportError as exc:  # pragma: no cover - 선택 의존성
        raise RuntimeError(
            "유튜브 업로드에는 추가 패키지가 필요합니다.\n"
            "  pip install -r requirements-youtube.txt\n"
            f"(원인: {exc})"
        ) from exc


def credentials_status() -> dict:
    secret = client_secret_path()
    token = token_path()
    try:
        _require_google_libs()
        libs = True
    except RuntimeError as exc:
        libs = False
        libs_error = str(exc)
    return {
        "client_secret": str(secret),
        "client_secret_exists": secret.exists(),
        "token": str(token),
        "token_exists": token.exists(),
        "google_libs": libs,
        "error": None if libs else libs_error,  # type: ignore[possibly-undefined]
        "ready": bool(secret.exists() and token.exists() and libs),
    }


def _load_credentials(interactive: bool = False):
    _require_google_libs()
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = token_path()
    creds = None
    if token.exists():
        creds = Credentials.from_authorized_user_file(str(token), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token.write_text(creds.to_json(), encoding="utf-8")
        return creds
    if not interactive:
        raise RuntimeError("유튜브 인증 토큰이 없습니다. 먼저 `python -m app.youtube_uploader --auth` 를 실행하세요.")
    secret = client_secret_path()
    if not secret.exists():
        raise RuntimeError(f"client_secret.json 이 없습니다: {secret}")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds


def authorize() -> dict:
    creds = _load_credentials(interactive=True)
    return {"authorized": bool(creds and creds.valid), "token": str(token_path())}


def upload_video(
    video_path: Path,
    title: str,
    description: str = "",
    tags: Optional[list[str]] = None,
    privacy: str = "private",
    category_id: str = DEFAULT_CATEGORY,
    made_for_kids: bool = False,
    thumbnail: Optional[Path] = None,
) -> dict:
    """영상 1개 업로드. 반환: {"id": ..., "url": ...}"""
    _require_google_libs()
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    video_path = Path(video_path)
    if not video_path.exists():
        raise FileNotFoundError(str(video_path))
    if privacy not in ("private", "unlisted", "public"):
        raise ValueError("privacy 는 private/unlisted/public 중 하나")

    description = description or ""
    if "#shorts" not in description.lower():
        description = (description + "\n\n#Shorts").strip()

    creds = _load_credentials(interactive=False)
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": [t.lstrip("#") for t in (tags or [])][:30],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(made_for_kids),
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=4 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"  업로드 {int(status.progress() * 100)}%", flush=True)

    video_id = response.get("id", "")
    if thumbnail and Path(thumbnail).exists():
        try:
            youtube.thumbnails().set(videoId=video_id, media_body=str(thumbnail)).execute()
        except Exception as exc:  # 썸네일은 채널 인증 여부에 따라 실패할 수 있다
            print(f"  (썸네일 설정 실패: {exc})", file=sys.stderr)
    return {"id": video_id, "url": f"https://youtube.com/shorts/{video_id}"}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="유튜브 업로드 도우미")
    parser.add_argument("--auth", action="store_true", help="OAuth 인증(브라우저 열기)")
    parser.add_argument("--status", action="store_true", help="인증 파일 상태 확인")
    parser.add_argument("--upload", help="업로드할 mp4 경로")
    parser.add_argument("--title", default="", help="영상 제목")
    parser.add_argument("--description", default="", help="영상 설명")
    parser.add_argument("--tags", default="", help="쉼표 구분 태그")
    parser.add_argument("--privacy", default="private", choices=["private", "unlisted", "public"])
    args = parser.parse_args(argv)

    if args.status:
        import json

        print(json.dumps(credentials_status(), ensure_ascii=False, indent=2))
        return 0
    if args.auth:
        print(authorize())
        return 0
    if args.upload:
        result = upload_video(
            Path(args.upload),
            title=args.title or Path(args.upload).stem,
            description=args.description,
            tags=[t.strip() for t in args.tags.split(",") if t.strip()],
            privacy=args.privacy,
        )
        print(result)
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
