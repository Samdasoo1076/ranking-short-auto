# ── 랭킹 쇼츠 자동 편집기 (CPU only / 6GB RAM 기준) ─────────────────────────
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Seoul \
    VIDEO_THREADS=1 \
    VIDEO_PRESET=veryfast \
    FONT_PATH=/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc

# ffmpeg(정적 필터 포함) + 한글 폰트(Noto Sans CJK) + 헬스체크용 curl
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-noto-cjk \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# 샘플 밈/효과음/BGM (없으면 첫 실행 때 자동 생성되지만, 이미지에 넣어 두면 즉시 동작)
COPY memes ./memes
COPY sfx ./sfx
COPY bgm ./bgm
COPY catalog.json* ./
COPY README.md ./
COPY tests ./tests

RUN mkdir -p output cache

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fs http://127.0.0.1:8000/healthz || exit 1

# 렌더는 CPU 를 오래 쓰기 때문에 워커는 1개 + 내부 스레드로 처리합니다.
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "75"]
