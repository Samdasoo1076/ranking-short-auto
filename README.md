# 🎬 랭킹 쇼츠 자동 편집기

**주제 한 줄 + 편집 지침만 넣으면, `TOP 5` 카운트다운 랭킹 쇼츠(1080×1920 MP4)를 끝까지 자동으로 만들어 줍니다.**
대본 작성 → 밈/효과음 자동 매칭 → 한국어 AI 나레이션 → 컷 편집·자막·순위 배지 → 오디오 믹스 → MP4 렌더.

- 서버: `https://github.com/Samdasoo1076/ranking-short-auto`
- 샘플 영상: [`samples/ranking_sample_1080x1920.mp4`](samples/ranking_sample_1080x1920.mp4) — 28.9초, 데모 대본 + **실제 한국어 edge-tts 음성**
- 무료로 돌아감: LLM은 Groq/Gemini/OpenRouter 무료 API, 음성은 `edge-tts`(키 불필요), 렌더는 ffmpeg+Pillow. **GPU 불필요**, 6GB RAM / 1.5 vCPU 급 인스턴스에서 동작.

---

## 1. 무엇을 넣고 무엇이 나오나

**입력 (웹 화면 또는 CLI)**

| 항목 | 예시 |
|---|---|
| 주제 | `가성비 무선 키보드`, `편의점 신상 과자`, `2026 상반기 노트북` |
| 편집 지침 | `반말로 짧게 끊어서, 템포 빠르게. 자막은 12자 안쪽. 밈은 1위에서 크게 터뜨리고 효과음은 순위 공개마다.` |

**출력**

- `1080×1920` 세로 MP4 (H.264 + AAC, 유튜브 쇼츠/네이버 클립 규격)
- 상단 고정 제목 바 + 순위 배지(`5위`→`1위`) + 굵은 한글 자막 + 밈 카드
- 컷마다 줌인/줌아웃/펀치/흔들림/팬 모션, 배지 팝 등장 애니메이션
- 나레이션 + 효과음 + BGM 자동 믹스(라우드니스 정규화)
- 같은 이름의 `.json` 타임라인(대본·컷 길이·사용한 밈/효과음 기록) → 재현/수정용

---

## 2. 주요 기능

| 기능 | 설명 |
|---|---|
| 🧠 대본 자동 생성 | Groq · Gemini · OpenRouter **무료 API**(OpenAI 호환)로 TOP N 대본 JSON 생성. 키가 없으면 **데모 모드**로 바로 동작 |
| 🗂 밈 자동 매칭 | `memes/`·`sfx/`를 스캔해 `catalog.json`의 태그/설명을 LLM 프롬프트에 넣고 **정확한 파일명**을 고르게 함. 오타·태그로도 매칭되는 관대한 리졸버 내장 |
| 🎙 한국어 TTS | `edge-tts` 신경망 음성(인준/선히/현수 등 7종). 문장별 WAV 생성 후 **샘플 단위로 길이 측정** → 컷과 음성이 어긋나지 않음 |
| ✂️ 컷 편집/모션 | `zoom_in` `zoom_out` `punch` `shake` `pan_left` `pan_right` `static` |
| 🏷 순위 배지/자막 | Pillow로 RGBA 레이어를 그려 ffmpeg에 **rawvideo 파이프**로 밀어넣음 → ffmpeg 빌드·폰트 설정과 무관하게 한글이 절대 깨지지 않음 |
| 🔊 오디오 믹스 | 나레이션 + 효과음(컷 시작점에 배치) + BGM 루프, `loudnorm`으로 -14 LUFS 근처로 정리 |
| 🌐 웹 UI | 주제/지침 입력, 대본 미리보기, 진행률, 영상 미리보기·다운로드, 밈 업로드/삭제 |
| ⌨️ CLI | cron/무인 자동화용. `python -m app.cli --topic "..."` |
| 📤 유튜브 업로드(선택) | YouTube Data API v3 OAuth 헬퍼. 기본 업로드는 `private` |
| 💬 디스코드 봇 | 채팅(`!쇼츠`)·멘션·DM 으로 주문 → 완성 MP4 첨부 (10MB 초과 시 자동 재압축) |
| 🧪 테스트 | 109개 테스트(카탈로그/대본/JSON 검증/TTS/서버/디스코드 봇/실제 MP4 렌더 검증) |

---

## 3. 빠른 시작

### 3-1. Docker (권장 · Altare.gg 등 무료 서버)

```bash
git clone https://github.com/Samdasoo1076/ranking-short-auto.git
cd ranking-short-auto
cp .env.example .env         # (선택) GROQ_API_KEY=... 넣으면 실제 대본 생성
docker compose up -d --build
```

→ 브라우저에서 `http://서버주소:8000` 접속. (이미지에 ffmpeg + `fonts-noto-cjk`가 포함됩니다)

### 3-2. 리눅스에 직접 설치 (Ubuntu/Debian)

```bash
sudo apt-get update && sudo apt-get install -y ffmpeg fonts-noto-cjk python3-venv
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.server:app --host 0.0.0.0 --port 8000
```

> ffmpeg가 없는 환경이면 `pip install imageio-ffmpeg`만으로도 정적 ffmpeg 바이너리를 자동으로 찾아 씁니다(개발/테스트용).

### 3-3. CLI로 바로 한 편

```bash
# 대본만 확인
python -m app.cli --topic "가성비 무선 키보드" --guidelines "반말, 템포 빠르게" --plan-only

# 실제 렌더
python -m app.cli --topic "가성비 무선 키보드" \
  --guidelines "반말로 짧게. 자막 12자 이내. 1위에서 밈 크게." \
  --ranks 5 --voice ko-KR-InJoonNeural --rate "+16%"
```

---

## 4. 웹 화면 사용법

1. **주제** 입력 → **편집 지침** 입력(아래 예시 참고)
2. 순위 개수 / 목소리 / 말 속도 선택
3. (선택) LLM 제공자와 API 키 입력 — 비우면 데모 모드
4. **[대본만 미리보기]** 로 컷 구성을 먼저 확인
5. **[영상 생성]** → 진행률 확인 → 미리보기 / **MP4 다운로드** / 타임라인 JSON
6. 아래 **라이브러리**에서 밈·효과음을 바로 업로드/삭제

### 편집 지침 잘 쓰는 법 (그대로 복붙해도 됨)

```text
말투: 반말, 문장은 20자 안쪽으로 끊기
템포: 1컷 3초 내외, 인트로는 2초
자막: 12자 이내, 숫자는 크게, 마침표 없이
밈: 5위·2위·1위에서 크게, 중간에는 자막 위주
효과음: 순위 공개마다 '딩', 반전에는 '붐'
마무리: "여러분 픽은?" 으로 끝내기
```

지침의 특정 단어는 자동으로 수치에 반영됩니다.

| 지침에 들어간 말 | 자동 조정 |
|---|---|
| `빠르게`, `템포`, `속도감`, `숏폼` | 나레이션 속도 `+16%` |
| `차분`, `느리`, `여유` | 나레이션 속도 `+2%` |
| `자막 크게`, `큰 자막` | 자막 폰트 +14px |
| `자막 작게` | 자막 폰트 -14px |
| `반말`/`음슴체` ↔ `존댓말`/`해요체` | 데모 대본의 말투 선택 |

---

## 5. 폴더 구조

```text
ranking-short-auto/
├── app/
│   ├── config.py          # 환경변수 설정, ffmpeg 탐색, LLM 프로바이더 프리셋
│   ├── assets.py          # 샘플 밈 PNG·효과음 WAV·BGM 루프를 코드로 생성
│   ├── catalog.py         # memes/·sfx/ 스캔 + catalog.json 태그 관리 + 파일명 리졸버
│   ├── fonts.py           # 한글 폰트 탐색(Noto CJK 등)·줄바꿈 유틸
│   ├── planner.py         # LLM 호출/JSON 검증/데모 대본 → Timeline
│   ├── tts.py             # edge-tts 문장별 합성, 정확한 길이 측정, 무음 폴백
│   ├── renderer.py        # Pillow 레이어 + ffmpeg 파이프라인 (영상/오디오)
│   ├── server.py          # FastAPI 웹 UI + REST API + 작업 큐 + 봇 lifespan
│   ├── discord_bot.py     # 디스코드 봇(명령 파싱·권한·렌더·10MB 재압축)
│   ├── runtime.py         # 프로세스 공용 렌더 락(웹 UI ↔ 봇 직렬화)
│   ├── index.html         # 웹 UI (외부 CDN 없이 단일 파일)
│   ├── cli.py             # CLI 진입점
│   └── youtube_uploader.py# (선택) 유튜브 업로드
├── memes/                 # 밈 이미지 + catalog.json (샘플 6종 포함)
├── sfx/                   # 효과음 (샘플 4종: ding/whoosh/boom/pop)
├── bgm/                   # 배경음 루프(loop.wav, 교체 가능)
├── samples/               # 렌더 샘플 MP4 + 타임라인 JSON
├── scripts/smoke_server.py# 실제 서버 기동 후 HTTP 전 과정 스모크 테스트
├── tests/                 # pytest 109개
├── Dockerfile · docker-compose.yml
├── requirements*.txt · .env.example
└── catalog.json           # 밈/효과음 태그 데이터 (자동 생성·수정 가능)
```

---

## 6. 대본 엔진 (무료 LLM 키)

키가 없으면 **데모 모드**로 전체 파이프라인이 그대로 돌아갑니다(예시 대본). 실제 주제에 맞는 대본을 원하면 아래 중 하나만 넣으세요.

| 제공자 | 키 발급 | 기본 모델 | 비고 |
|---|---|---|---|
| **Groq** (추천) | https://console.groq.com/keys | `qwen/qwen3.8-27b` | 무료·매우 빠름(초당 수백 토큰) |
| **Google Gemini** | https://aistudio.google.com/app/apikey | `gemini-2.5-flash` | 무료 티어, 한국어 자연스러움 |
| **OpenRouter** | https://openrouter.ai/keys | `meta-llama/llama-3.3-70b-instruct:free` | `:free` 모델은 무료(속도 변동) |

```bash
# .env
LLM_PROVIDER=groq
GROQ_API_KEY=gsk_...
# 모델을 바꾸고 싶으면
# LLM_MODEL=llama-3.1-8b-instant
```

- 프로바이더를 비우면 **키가 설정된 것 자동 선택**, 아무 키도 없으면 데모 모드.
- Groq 무료 티어는 분당 토큰(TPM) **8,000** 이라 프롬프트가 길면 `429 Request too large` 가 납니다. 그래서 스키마를 공백 없는 JSON 으로 압축해 넣고, 출력 토큰 예약을 순위 수에 맞춰 줄이며(`450 + 순위×170`, 최대 1,800), 429 가 나면 같은 키의 예비 모델(`qwen/qwen3.8-27b` → `openai/gpt-oss-20b` → `openai/gpt-oss-120b`)로 자동 재시도합니다.
- Groq 의 `openai/gpt-oss-*` 는 `reasoning_effort` 를 지정하지 않으면 추론 토큰이 출력 예산을 다 먹어 `content` 가 빈 응답으로 돌아옵니다. 그래서 이 모델들만 `reasoning_effort: "low"` 를 함께 보내고, 그래도 빈 응답이면(공백만 있는 경우 포함) 같은 모델을 다시 부르지 않고 다음 예비 모델로 넘어갑니다.
- 웹 화면에서 키를 넣으면 메모리에서만 쓰고 **디스크에 저장하지 않습니다**.
- LLM이 스키마를 어기면 자동 재요청(최대 2회) → 그래도 실패하면 데모 대본으로 대체하고 타임라인 `notes`에 이유를 남깁니다.

### 타임라인 JSON (렌더러 입력 규격)

```json
{
  "title": "가성비 무선 키보드 TOP 5",
  "hook":  {"narration": "...", "caption": "TOP 5 시작", "meme": "fire.png", "sfx": "whoosh.wav", "effect": "zoom_in"},
  "items": [{"rank": 5, "name": "가성비 미쳤음", "narration": "...", "caption": "가격이 말이 안 됨",
             "meme": "money.png", "sfx": "ding.wav", "effect": "zoom_in"}],
  "outro": {"narration": "...", "caption": "너 픽은?", "meme": "clap.png", "sfx": "ding.wav"}
}
```

렌더 결과 옆에 같은 이름의 `.json`이 저장되어, 어떤 밈/효과음이 어디에 쓰였는지 그대로 확인할 수 있습니다.

---

## 7. 밈·효과음 추가하기

1. `memes/`(png·jpg·webp·gif) 또는 `sfx/`(wav·mp3·ogg·m4a)에 파일을 넣습니다.
   - 웹 UI의 **업로드**를 쓰면 태그까지 바로 지정할 수 있습니다.
2. `catalog.json`에 태그가 자동 추가됩니다. 더 정확히 하고 싶으면 직접 수정하세요.

```json
{
  "version": 1,
  "memes": {
    "shock.png":  {"tags": ["충격", "놀람", "반전", "shock"], "desc": "놀라운 사실을 꺼낼 때 쓰는 충격 반응"},
    "money.png":  {"tags": ["돈", "가격", "가성비", "money"], "desc": "가격·가성비 이야기"}
  },
  "sfx": {
    "ding.wav": {"tags": ["정답", "알림", "순위공개"], "desc": "맑은 종소리"}
  }
}
```

**태그가 곧 매칭 품질입니다.** LLM은 `파일명 | 태그 | 설명` 목록만 보고 고르므로,
`desc`에 "언제 쓰는지"를 한 줄 적어두면 매칭이 확 좋아집니다.

- 권장 크기: 밈 이미지 **정사각형 720~1080px**(카드에 맞춰 자동 크롭/축소), GIF는 **첫 프레임** 사용
- 효과음은 1초 안팎, BGM은 `bgm/`의 첫 파일을 루프로 씁니다(없으면 생략)
- 라이브러리를 갱신하려면 웹의 **[카탈로그 새로고침]** 또는 `python -m app.cli --refresh`(아래 CLI 표 참고)

---

## 8. 자막·디자인 바꾸기

`.env`에서 조정합니다(모두 1080 기준 픽셀).

```bash
CAPTION_SIZE=86     # 자막 크기
TITLE_SIZE=50       # 상단 제목 크기
BADGE_SIZE=104      # 순위 배지 크기
BRAND_TEXT=         # 워터마크 텍스트(비우면 표시 안 함)
FONT_PATH=/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc
BGM_VOLUME=0.09
SFX_VOLUME=0.6
VOICE_GAP=0.18      # 컷 사이 여백(초)
```

- 폰트는 `FONT_PATH` → Noto Sans CJK Bold → 나눔고딕 → 시스템 한글 폰트 순으로 자동 탐색합니다.
- 순위별 색상: 5위 파랑 → 4위 초록 → 3위 노랑 → 2위 주황 → 1위 빨강(고정 팔레트, `renderer.ACCENTS`에서 변경 가능)

---

## 9. Altare.gg 무료 티어에 올리기 (6GB RAM · 1.5 vCPU · 10GB)

1. **Docker 앱**으로 배포 → 이 저장소를 연결하거나 `docker compose up -d --build`
2. 포트 **8000** 노출 (외부 도메인은 플랫폼의 프록시 설정 사용)
3. 환경변수에 `.env` 값 입력, 볼륨은 `memes/ sfx/ bgm/ output/ cache/`를 영구 볼륨으로 연결
4. 리소스 실측치 (2 vCPU 환경 기준)

| 항목 | 값 |
|---|---|
| 30초 영상(1080×1920, 30fps) 렌더 | **약 50~80초** / 1회 |
| 메모리 사용 | 렌더 중 400~700MB |
| 결과물 크기 | 28.9초 = **2.4MB** |
| TTS 캐시 | 같은 문장은 재합성 안 함 → 반복 작업이 빨라짐 |

5. **디스크 관리**: 렌더가 끝나면 `output/`의 오래된 MP4를 자동으로 20개까지만 남깁니다. `cache/tts`는 지워도 다음 렌더 때 다시 만들어집니다.
6. **보안**: 이 앱에는 로그인이 없습니다. 주소를 아는 사람은 누구나 렌더를 돌릴 수 있으니, 공개 인터넷에 그대로 열지 말고 플랫폼 인증이나 리버스 프록시 Basic Auth를 앞에 두세요.

```nginx
# nginx 예시
location / {
    auth_basic "ranking shorts";
    auth_basic_user_file /etc/nginx/.htpasswd;
    proxy_pass http://127.0.0.1:8000;
    proxy_read_timeout 900s;   # 렌더가 길어도 끊기지 않게
    client_max_body_size 50m;  # 밈 업로드
}
```

---

## 10. 디스코드 봇 (선택)

웹 화면 대신 **디스코드 채팅으로 주문**할 수 있습니다. 봇은 웹 서버와 **같은 프로세스**에서
백그라운드로 돌기 때문에, Altare 같은 무료 서버에서 추가 배포나 포트 없이 그대로 씁니다.

### 10-1. 준비 (Discord Developer Portal)

1. <https://discord.com/developers/applications> → **New Application** → **Bot** → **Reset Token** → 값 복사 (한 번만 보입니다)
2. 같은 화면의 **Privileged Gateway Intents** 에서 **MESSAGE CONTENT INTENT** 를 **켜기**
   — 이걸 켜지 않으면 `!쇼츠` 같은 명령이 봇에 닿지 않습니다 (봇 로그에 `PrivilegedIntentsRequired`가 뜨면 이 설정이 꺼진 것입니다)
3. **OAuth2 → URL Generator** → scopes `bot` → permissions `Send Messages`, `Attach Files`, `Read Message History` → 생성된 URL 로 서버에 초대

### 10-2. 환경변수

```bash
# .env (docker compose 는 이 파일을 자동으로 읽습니다)
DISCORD_BOT_TOKEN=여기에_복사한_토큰
# 비우면 전체 허용, 넣으면 해당 Discord user ID 만 허용 (쉼표 구분)
DISCORD_ALLOWED_USER_IDS=123456789012345678,987654321098765432
# 디스코드 일반 서버 첨부 한도 10MB 기준. 넘으면 목표치로 자동 재압축
# DISCORD_MAX_UPLOAD_MB=10
# DISCORD_TARGET_UPLOAD_MB=9.5
```

| 변수 | 기본값 | 설명 |
|---|---|---|
| `DISCORD_BOT_TOKEN` | (없음) | **비어 있으면 봇을 켜지 않고 웹 서버만 동작**합니다 |
| `DISCORD_ALLOWED_USER_IDS` | (없음) | 쉼표 구분 user ID. 비우면 모든 사용자 허용 |
| `DISCORD_MAX_UPLOAD_MB` | `10` | 이 용량을 넘으면 재압축 시도 |
| `DISCORD_TARGET_UPLOAD_MB` | `9.5` | 재압축 목표 용량 |

### 10-3. 쓰는 법

| 입력 | 결과 |
|---|---|
| `!쇼츠 자취생이 공감하는 편의점 꿀조합 TOP 5` | 영상 제작 |
| `!쇼츠 편의점 꿀조합 \| 반말, 템포 빠르게, 자막 12자` | 주제 + 편집 지침 (`\|` 로 구분) |
| `!shorts ...` | 영문 명령도 동일하게 동작 |
| `@봇 자취생 꿀조합` (멘션) / **DM** 으로 지침만 | 똑같이 제작으로 처리 |
| `!상태` / `!status` | AI provider · ffmpeg 인식 여부 · 밈/효과음 개수 · 업로드 한도 |
| `!도움` / `!help` | 사용법 안내 |

- 접수하면 `🎬 제작 시작할게! (주제)` 를 보내고, 렌더 중에는 진행률을 **10여 초 간격으로 수정**합니다.
- 완성되면 MP4를 **첨부**하고 `데모 모드 vs 실제 AI`, 길이·해상도·용량, 소요 시간을 함께 알려 줍니다.
- 10MB를 넘으면 영상 길이로 비트레이트를 역산해 **9.5MB 이하로 자동 재압축**하고, 그래도 안 되면 용량과 함께 웹 다운로드 안내를 붙입니다.
- 렌더는 **스레드**에서 돌아 웹 서버의 이벤트 루프를 막지 않고, 웹 UI와 **같은 렌더 락**을 써서 한 번에 한 편만 렌더합니다.
- 실패하면 원인을 한 줄로 회신하고 봇은 계속 살아 있습니다.
- 봇만 따로 띄우고 싶으면: `DISCORD_BOT_TOKEN=... python -m app.discord_bot`
- 배포 상태는 웹의 `GET /api/status` → `discord` 필드(`configured` · `running` · `connected` · `error`)에서 볼 수 있습니다.
- uvicorn 워커는 **1개로 유지**하세요. 워커를 늘리면 같은 토큰으로 봇이 여러 번 로그인해 메시지가 중복될 수 있습니다.

---

## 11. 유튜브 업로드 (선택)

```bash
pip install -r requirements-youtube.txt

# 1) Google Cloud Console → YouTube Data API v3 사용 설정
# 2) OAuth 클라이언트(데스크톱 앱) → JSON 다운로드 → client_secret.json 으로 저장
python -m app.youtube_uploader --auth      # 브라우저 인증 → token.json 생성
python -m app.youtube_uploader --status    # 준비 상태 확인

# 렌더 + 업로드 (기본 비공개)
python -m app.cli --topic "편의점 신상 과자" --upload --privacy private
```

- 업로드 기본값은 **private**(비공개)입니다. 검토 후 직접 공개로 바꾸세요.
- 설명에 `#Shorts`가 자동으로 붙습니다. 9:16·60초 이하면 쇼츠로 인식됩니다.

---

## 12. CLI 레퍼런스

```bash
python -m app.cli --help
```

| 옵션 | 설명 |
|---|---|
| `--topic "..."` | 주제 (필수) |
| `--guidelines "..."` / `--guidelines-file file.txt` | 편집 지침 |
| `--ranks 5` | 순위 개수 (2~10) |
| `--voice ko-KR-SunHiNeural` | 목소리 (`--list-voices`로 목록) |
| `--rate "+16%"` | 말 속도 |
| `--out path.mp4` | 출력 경로 (기본 `output/날짜-제목.mp4`) |
| `--demo` | API 키 없이 데모 대본 |
| `--plan-only` | 대본만 출력 |
| `--json out.json` | 타임라인 JSON 저장 |
| `--width/--height/--fps` | 해상도/프레임레이트 오버라이드 |
| `--silent-tts` | 무음으로 렌더(빠른 테스트) |
| `--upload --privacy private\|unlisted\|public` | 유튜브 업로드 |
| `--list-assets` / `--list-voices` | 라이브러리/음성 목록 |
| `--refresh` | `memes/`·`sfx/` 재스캔 후 `catalog.json` 갱신 |

**cron 예시 (매일 오전 9시 한 편)**

```cron
0 9 * * * cd /opt/ranking-short-auto && .venv/bin/python -m app.cli \
  --topic "오늘의 $RANDOM" --guidelines-file guidelines.txt --out output/daily-$(date +\%F).mp4 >> logs/daily.log 2>&1
```

---

## 13. 테스트

```bash
pip install -r requirements-dev.txt
pytest                       # 109 passed, 1 skipped (edge-tts 네트워크 테스트)
ruff check                   # 린트 (ruff.toml 기준)
EDGE_TTS_TEST=1 pytest tests/test_tts.py -k edge   # 실제 TTS까지 확인
python scripts/smoke_server.py                     # 실제 uvicorn 기동 후 HTTP 전 과정
```

`tests/test_render.py`는 **진짜 mp4를 렌더해서** 해상도(9:16)·fps·길이·오디오 트랙·자막 픽셀·모션 변화까지 확인합니다(ffmpeg 없으면 자동 skip).

---

## 14. 동작 원리 (설계 메모)

- **한글 자막이 절대 깨지지 않는 이유** — `drawtext`/`libass`는 ffmpeg 빌드와 폰트 설정에 따라 한글이 □로 나오는 일이 잦습니다. 이 프로젝트는 제목·배지·자막을 **Pillow로 RGBA PNG 레이어**로 그리고, 프레임을 `rawvideo`로 ffmpeg에 파이프해 `overlay` 합니다. 폰트 파일만 있으면 어떤 ffmpeg에서도 동일하게 나옵니다.
- **컷과 음성이 정확히 붙는 이유** — 문장별 WAV를 만든 뒤 `wave` 모듈로 **샘플 수**를 세어 길이를 잽니다(추정 아님). 컷 길이 = 음성 길이 + 여백. 컷 시작 시각에 효과음을 `adelay`로 배치합니다. 믹스에 들어가는 모든 링크는 `aresample=48000,aformat=...channel_layouts=stereo` 로 채널 레이아웃을 명시하고 출력에도 `-ac 2` 를 줍니다. ffmpeg 7.1+ 는 레이아웃 자동 추정을 끄기 때문에, 비워 두면 ffmpeg 9 의 aac 인코더와 협상하다 `Cannot select channel layout` 로 죽습니다.
- **같은 효과음을 여러 컷에서 써도 안전** — 효과음 파일은 입력으로 한 번만 열고, 반복 사용은 `asplit` 으로 나눕니다. 입력 스트림을 여러 체인에서 직접 중복 소비하지 않습니다.
- **CPU만으로 30fps 1080×1920** — 배경(줌 여유 1.25배)을 컷마다 한 번만 만들고, 프레임에서는 크롭+리사이즈만 합니다. 8코어 없이도 30초 영상이 1분 안팎에 나옵니다.
- **네트워크가 죽어도 렌더는 계속** — edge-tts가 실패하면 해당 문장을 추정 길이의 무음으로 대체하고 `notes`에 남깁니다. 파이프라인이 멈추지 않습니다.

---

## 15. 트러블슈팅

| 증상 | 해결 |
|---|---|
| `ffmpeg 를 찾을 수 없습니다` | `apt-get install -y ffmpeg` 또는 `FFMPEG_BIN=/path/ffmpeg`, 개발 환경이면 `pip install imageio-ffmpeg` |
| 한글이 □□□로 나옴 | `apt-get install -y fonts-noto-cjk` 또는 `.env`에 `FONT_PATH=/경로/NotoSansCJK-Bold.ttc` |
| `edge-tts 실패` / 무음 영상 | 서버에서 Microsoft 음성 서비스 접속이 막힌 경우입니다. 프록시 허용, 또는 `TTS_ENGINE=edge` 유지한 채 재시도. 급하면 `--silent-tts`로 구조만 확인 |
| LLM `429` / `rate limit` | 무료 한도 초과. Groq 은 예비 모델로 자동 재시도하고, 모든 모델이 막히면 데모 대본으로 대체합니다(1분 뒤 다시 시도). 다른 프로바이더 키로 바꿔도 됩니다 |
| 렌더가 너무 느림 | `VIDEO_THREADS=1`, `VIDEO_PRESET=veryfast`, `VIDEO_FPS=24`, `RANKS=5` 유지. 테스트는 `--width 360 --height 640` |
| 메모리 부족(OOM) | `docker-compose.yml`의 `mem_limit` 확인, 동시 렌더는 1개로 제한되어 있습니다(내부 세마포어) |
| 밈이 안 나옴 | `catalog.json`의 `tags`/`desc` 확인 → 웹 **[카탈로그 새로고침]** → 대본 미리보기에서 `밈` 값 확인 |
| 디스코드 봇이 명령에 반응 없음 | Developer Portal → Bot → **Message Content Intent** 활성화 후 재시작. 채널 권한(`Send Messages`, `Attach Files`)도 확인 |
| 봇 로그 `LoginFailure` | `DISCORD_BOT_TOKEN` 오타/만료 → Developer Portal 에서 **Reset Token** 후 `.env` 갱신 |
| 봇이 영상 대신 "용량 초과" 안내 | 10MB 넘고 자동 재압축도 실패. `VIDEO_CRF=26~28` 또는 `RANKS=3~4`로 원본을 가볍게 |
| `오디오 믹스 실패: ... Cannot select channel layout ...` | ffmpeg 7.1+ 부터 채널 레이아웃 자동 추정이 꺼져 생기던 문제입니다. 지금은 모든 오디오 링크를 `aformat=...channel_layouts=stereo` 로 고정하고 출력에도 `-ac 2` 를 줍니다(2026-11 수정). 예전 사본이면 `git pull` 후 재시도 |
| Docker 볼륨 권한 오류 | 호스트 폴더 소유자를 컨테이너 사용자에 맞추거나 `chmod -R 777 memes sfx bgm output cache`(개인 서버 한정) |

---

## 16. 한계와 다음 단계

- 밈은 **정지 이미지/GIF 첫 프레임** 기반입니다(동영상 클립 합성은 미지원).
- 자동 얼굴 추적·스톡 영상 검색은 없습니다(무료·저사양 유지 목적).
- 대본 품질은 넣은 LLM과 지침에 크게 좌우됩니다. 같은 주제로 3~4번 뽑아 비교해 보세요.
- 로드맵 후보: 컷별 다중 밈, 자막 타자기 효과, 순위별 진행 인디케이터, 네이버 클립 업로드, 대본 편집 UI.

---

## 라이선스

아직 라이선스를 지정하지 않았습니다. 원하는 라이선스 파일(`LICENSE`)을 추가해 주세요.
