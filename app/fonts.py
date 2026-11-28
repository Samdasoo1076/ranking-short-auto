"""한글 폰트 탐색/로딩.

ffmpeg 의 drawtext·libass 필터는 폰트 설정에 따라 한글이 깨지기 쉬워서,
이 프로젝트는 모든 한글 텍스트를 Pillow 로 그려 PNG/RGBA 레이어로 합성한다.
그래서 폰트 파일 경로만 확보하면 ffmpeg 빌드와 무관하게 안정적으로 렌더된다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import ImageFont

# 굵은 폰트를 우선. Docker 이미지(fonts-noto-cjk) 기준 경로를 먼저 둔다.
BOLD_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Bold.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/nanum/NanumGothicExtraBold.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/truetype/nanum/NanumSquareB.ttf",
    "C:/Windows/Fonts/malgunbd.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
)
REGULAR_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "C:/Windows/Fonts/malgun.ttf",
    "/System/Library/Fonts/AppleGothic.ttf",
)


def _fc_match() -> Optional[str]:
    """fontconfig 로 한글 폰트를 찾는다 (최후 수단)."""
    if not shutil.which("fc-match"):
        return None
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", ":lang=ko"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        path = (out.stdout or "").strip()
        if path and Path(path).exists():
            return path
    except Exception:
        return None
    return None


@lru_cache(maxsize=8)
def find_font(prefer_bold: bool = True) -> Path:
    """사용 가능한 한글 폰트 경로를 반환한다. 없으면 RuntimeError."""
    env_font = os.environ.get("FONT_PATH")
    if env_font and Path(env_font).exists():
        return Path(env_font)

    candidates = (BOLD_CANDIDATES + REGULAR_CANDIDATES) if prefer_bold else (REGULAR_CANDIDATES + BOLD_CANDIDATES)
    for candidate in candidates:
        if Path(candidate).exists():
            return Path(candidate)
    matched = _fc_match()
    if matched:
        return Path(matched)
    raise RuntimeError(
        "한글 폰트를 찾을 수 없습니다. `apt-get install -y fonts-noto-cjk` 로 설치하거나 "
        "FONT_PATH 환경변수에 .ttf/.otf 경로를 지정하세요."
    )


@lru_cache(maxsize=64)
def _load(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def load_font(size: int, prefer_bold: bool = True, path: Optional[str] = None) -> ImageFont.FreeTypeFont:
    target = Path(path) if path else find_font(prefer_bold)
    return _load(str(target), max(8, int(size)))


def text_width(font: ImageFont.FreeTypeFont, text: str) -> int:
    try:
        return int(round(font.getlength(text)))
    except AttributeError:  # 아주 오래된 Pillow
        return font.getbbox(text)[2]


def wrap_text(font: ImageFont.FreeTypeFont, text: str, max_width: int, max_lines: int = 2) -> list[str]:
    """단어 단위 줄바꿈. 한글은 공백 기준으로 자르고, 한 단어가 너무 길면 글자 단위로 자른다."""
    text = (text or "").strip()
    if not text:
        return []
    words = text.split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if text_width(font, trial) <= max_width or not current:
            # 한 단어 자체가 넘치면 글자 단위로 쪼갠다.
            if text_width(font, trial) > max_width:
                if current:
                    lines.append(current)
                    current = ""
                chunk = ""
                for char in word:
                    if text_width(font, chunk + char) <= max_width:
                        chunk += char
                    else:
                        lines.append(chunk)
                        chunk = char
                current = chunk
            else:
                current = trial
        else:
            lines.append(current)
            current = word
        if len(lines) >= max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines[:max_lines]
