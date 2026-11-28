"""샘플 밈 이미지 / 효과음 / BGM 을 코드로 생성한다.

사용자가 자기 밈·효과음을 올리기 전에도 바로 영상이 나오도록, 외부 파일 없이
Pillow 와 파이썬 표준 라이브러리(wave, math, random)만으로 만든다.
결과물은 모두 `memes/`, `sfx/`, `bgm/` 에 저장되고 사용자가 자유롭게 교체하면 된다.
"""
from __future__ import annotations

import math
import random
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .fonts import load_font, text_width, wrap_text

SAMPLE_RATE = 44100


# --------------------------------------------------------------------------- #
# 밈 이미지
# --------------------------------------------------------------------------- #
def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    img = Image.new("RGB", (1, height))
    pixels = img.load()
    for y in range(height):
        ratio = y / max(1, height - 1)
        pixels[0, y] = (
            int(top[0] + (bottom[0] - top[0]) * ratio),
            int(top[1] + (bottom[1] - top[1]) * ratio),
            int(top[2] + (bottom[2] - top[2]) * ratio),
        )
    return img.resize((width, height), Image.BILINEAR)


def _draw_meme(word: str, sub: str, top: tuple[int, int, int], bottom: tuple[int, int, int], accent: tuple[int, int, int], out: Path, size: int = 720) -> Path:
    img = _vertical_gradient((size, size), top, bottom).convert("RGBA")
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    # 배경 장식: 큰 원 + 대각선
    draw.ellipse(
        (-size * 0.25, -size * 0.35, size * 0.55, size * 0.45),
        fill=(255, 255, 255, 18),
    )
    draw.ellipse(
        (size * 0.6, size * 0.55, size * 1.2, size * 1.15),
        fill=(accent[0], accent[1], accent[2], 46),
    )

    # 메인 단어 (자동 축소)
    font_size = int(size * 0.30)
    word_font = load_font(font_size)
    while text_width(word_font, word) > size * 0.82 and font_size > 40:
        font_size -= 6
        word_font = load_font(font_size)

    # 그림자 + 외곽선 + 본문
    w = text_width(word_font, word)
    x = (size - w) / 2
    y = size * 0.32
    draw.text((x + 8, y + 10), word, font=word_font, fill=(0, 0, 0, 150))
    draw.text((x, y), word, font=word_font, fill=(255, 255, 255, 255),
              stroke_width=max(6, size // 64), stroke_fill=(15, 15, 20, 255))

    # 보조 문구
    sub_font = load_font(int(size * 0.062))
    sub_lines = wrap_text(sub_font, sub, int(size * 0.8), max_lines=2)
    sy = size * 0.70
    for line in sub_lines:
        lw = text_width(sub_font, line)
        draw.text(((size - lw) / 2, sy), line, font=sub_font, fill=(255, 255, 255, 235),
                  stroke_width=3, stroke_fill=(0, 0, 0, 200))
        sy += int(size * 0.078)

    # 태그
    tag_font = load_font(int(size * 0.040))
    draw.text((int(size * 0.045), int(size * 0.045)), "SAMPLE", font=tag_font, fill=(255, 255, 255, 150))

    # 테두리
    draw.rounded_rectangle((4, 4, size - 5, size - 5), radius=int(size * 0.03),
                           outline=(255, 255, 255, 60), width=4)

    img = Image.alpha_composite(img, layer).filter(ImageFilter.SMOOTH)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out


MEME_SPECS: list[dict] = [
    {
        "file": "shock.png",
        "word": "충격",
        "sub": "이건 예상 못 했지",
        "top": (26, 30, 84),
        "bottom": (8, 10, 34),
        "accent": (104, 88, 255),
        "tags": ["충격", "놀람", "반전", "shock", "surprise", "wow"],
        "desc": "놀라운 사실을 꺼낼 때 쓰는 충격 반응",
    },
    {
        "file": "money.png",
        "word": "돈",
        "sub": "가격 보면 입 벌어짐",
        "top": (13, 71, 52),
        "bottom": (6, 32, 26),
        "accent": (0, 200, 120),
        "tags": ["돈", "가격", "가성비", "money", "price", "cheap"],
        "desc": "가격·가성비·이득 이야기에 쓰는 돈 밈",
    },
    {
        "file": "clap.png",
        "word": "짝짝짝",
        "sub": "이건 인정",
        "top": (92, 62, 8),
        "bottom": (45, 30, 4),
        "accent": (255, 196, 64),
        "tags": ["박수", "짝짝짝", "인정", "칭찬", "clap", "applause", "respect"],
        "desc": "칭찬/인정/1위 축하 장면",
    },
    {
        "file": "question.png",
        "word": "???",
        "sub": "이게 맞음?",
        "top": (52, 22, 78),
        "bottom": (24, 8, 40),
        "accent": (186, 104, 255),
        "tags": ["의문", "???", "물음표", "황당", "어이없음", "question", "confused", "huh"],
        "desc": "의문·황당·반전 의심 장면",
    },
    {
        "file": "fire.png",
        "word": "불",
        "sub": "지금 난리남",
        "top": (120, 28, 12),
        "bottom": (54, 10, 6),
        "accent": (255, 120, 48),
        "tags": ["화제", "불", "핫", "인기", "fire", "hot", "trend"],
        "desc": "요즘 난리난 화제·인기 아이템",
    },
    {
        "file": "success.png",
        "word": "성공",
        "sub": "이건 사야 됨",
        "top": (10, 74, 82),
        "bottom": (4, 30, 38),
        "accent": (64, 224, 208),
        "tags": ["성공", "추천", "득템", "success", "win", "pick"],
        "desc": "추천·득템·만족 장면",
    },
]


def _sfx_meta() -> dict[str, dict]:
    return {
        "ding.wav": {
            "tags": ["정답", "알림", "순위공개", "ding", "bell", "reveal"],
            "desc": "맑은 종소리, 순위 공개/정답 공개에 사용",
        },
        "whoosh.wav": {
            "tags": ["전환", "휙", "빠른컷", "whoosh", "transition", "swoosh"],
            "desc": "짧은 휘익 소리, 컷 전환에 사용",
        },
        "boom.wav": {
            "tags": ["충격", "강조", "쿵", "boom", "impact", "hit"],
            "desc": "낮은 쿵 소리, 충격/임팩트 강조",
        },
        "pop.wav": {
            "tags": ["팝", "등장", "가벼움", "pop", "click", "appear"],
            "desc": "짧은 팝, 자막·밈 등장에 사용",
        },
    }


def generate_sample_memes(memes_dir: Path, force: bool = False) -> list[Path]:
    created: list[Path] = []
    memes_dir = Path(memes_dir)
    memes_dir.mkdir(parents=True, exist_ok=True)
    for spec in MEME_SPECS:
        out = memes_dir / spec["file"]
        if out.exists() and not force:
            continue
        _draw_meme(spec["word"], spec["sub"], spec["top"], spec["bottom"], spec["accent"], out)
        created.append(out)
    return created


# --------------------------------------------------------------------------- #
# 효과음 합성
# --------------------------------------------------------------------------- #
def _write_wav(path: Path, samples: list[float], rate: int = SAMPLE_RATE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max(1e-9, max(abs(s) for s in samples))
    scale = 0.86 / peak if peak > 0.86 else 1.0
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        frames = bytearray()
        for sample in samples:
            value = int(max(-1.0, min(1.0, sample * scale)) * 32767)
            frames += int(value).to_bytes(2, "little", signed=True)
        handle.writeframes(bytes(frames))
    return path


def _ding(duration: float = 1.15) -> list[float]:
    out = []
    for i in range(int(duration * SAMPLE_RATE)):
        t = i / SAMPLE_RATE
        attack = min(1.0, t / 0.004)
        env = math.exp(-4.6 * t) * attack
        sample = (
            0.62 * math.sin(2 * math.pi * 1318.5 * t)
            + 0.34 * math.sin(2 * math.pi * 1975.5 * t) * math.exp(-5.0 * t)
            + 0.18 * math.sin(2 * math.pi * 2637.0 * t) * math.exp(-8.0 * t)
        )
        out.append(sample * env)
    return out


def _whoosh(duration: float = 0.55) -> list[float]:
    rng = random.Random(7)
    out = []
    state = 0.0
    total = int(duration * SAMPLE_RATE)
    for i in range(total):
        t = i / total
        noise = rng.uniform(-1.0, 1.0)
        cutoff = 0.02 + 0.45 * (t ** 1.6)
        state += cutoff * (noise - state)
        env = math.sin(math.pi * t) ** 2
        out.append(state * env * 2.2)
    return out


def _boom(duration: float = 0.95) -> list[float]:
    out = []
    phase = 0.0
    total = int(duration * SAMPLE_RATE)
    rng = random.Random(11)
    for i in range(total):
        t = i / SAMPLE_RATE
        progress = i / total
        freq = 62.0 * (1.0 - 0.45 * progress)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        env = math.exp(-4.2 * t)
        noise = rng.uniform(-1.0, 1.0) * math.exp(-26.0 * t) * 0.5
        out.append((math.sin(phase) * 0.95 + noise) * env)
    return out


def _pop(duration: float = 0.13) -> list[float]:
    out = []
    total = int(duration * SAMPLE_RATE)
    rng = random.Random(3)
    for i in range(total):
        t = i / SAMPLE_RATE
        env = math.exp(-38.0 * t)
        out.append((math.sin(2 * math.pi * 520 * t) * 0.8 + rng.uniform(-1, 1) * 0.25) * env)
    return out


def generate_sample_sfx(sfx_dir: Path, force: bool = False) -> list[Path]:
    sfx_dir = Path(sfx_dir)
    sfx_dir.mkdir(parents=True, exist_ok=True)
    builders = {
        "ding.wav": _ding,
        "whoosh.wav": _whoosh,
        "boom.wav": _boom,
        "pop.wav": _pop,
    }
    created = []
    for name, builder in builders.items():
        out = sfx_dir / name
        if out.exists() and not force:
            continue
        _write_wav(out, builder())
        created.append(out)
    return created


# --------------------------------------------------------------------------- #
# BGM 루프 (선택)
# --------------------------------------------------------------------------- #
def _bgm_loop(duration: float = 8.0) -> list[float]:
    """잔잔한 4코드 루프 + 낮은 킥. 볼륨은 믹스 단계에서 더 줄인다."""
    rate = SAMPLE_RATE
    total = int(duration * rate)
    out = [0.0] * total
    chords = [
        (220.00, 261.63, 329.63),   # Am
        (174.61, 220.00, 261.63),   # F
        (261.63, 329.63, 392.00),   # C
        (196.00, 246.94, 293.66),   # G
    ]
    chord_len = duration / len(chords)
    for note_index, chord in enumerate(chords):
        start = int(note_index * chord_len * rate)
        length = int(chord_len * rate)
        for i in range(length):
            t = i / rate
            # 느린 어택/릴리즈
            env = min(1.0, t / 0.35) * min(1.0, (chord_len - t) / 0.5)
            env = max(0.0, env) * 0.16
            sample = 0.0
            for freq in chord:
                sample += math.sin(2 * math.pi * freq * t) + 0.18 * math.sin(4 * math.pi * freq * t)
            sample /= len(chord)
            # 아주 약한 비브라토
            sample *= 1.0 + 0.04 * math.sin(2 * math.pi * 0.7 * t)
            index = start + i
            if index < total:
                out[index] += sample * env

    # 킥: 0.5초마다
    beat = 0.5
    t = 0.0
    while t < duration:
        start = int(t * rate)
        for i in range(int(0.16 * rate)):
            tt = i / rate
            index = start + i
            if index >= total:
                break
            out[index] += math.sin(2 * math.pi * 58 * tt) * math.exp(-22 * tt) * 0.35
        t += beat

    return out


def generate_sample_bgm(bgm_dir: Path, force: bool = False) -> list[Path]:
    bgm_dir = Path(bgm_dir)
    bgm_dir.mkdir(parents=True, exist_ok=True)
    out = bgm_dir / "loop.wav"
    if out.exists() and not force:
        return []
    _write_wav(out, _bgm_loop())
    return [out]


def generate_all(memes_dir: Path, sfx_dir: Path, bgm_dir: Path, force: bool = False) -> dict[str, list[str]]:
    return {
        "memes": [p.name for p in generate_sample_memes(memes_dir, force)],
        "sfx": [p.name for p in generate_sample_sfx(sfx_dir, force)],
        "bgm": [p.name for p in generate_sample_bgm(bgm_dir, force)],
    }


def meme_meta() -> dict[str, dict]:
    return {spec["file"]: {"tags": spec["tags"], "desc": spec["desc"]} for spec in MEME_SPECS}


def sfx_meta() -> dict[str, dict]:
    return _sfx_meta()
