"""9:16 세로 영상 렌더러.

설계 요점
---------
* 모든 한글 텍스트는 Pillow 로 RGBA 레이어에 그린다 → ffmpeg 의 drawtext/libass
  폰트 문제와 무관하게 어디서나 동일하게 나온다.
* 프레임은 Pillow 로 합성해 ffmpeg 에 rawvideo 로 파이프한다. 컷마다 줌/흔들림/
  팬 모션을 넣고, 순위 배지는 팝 애니메이션으로 등장한다.
* 오디오는 세그먼트별 TTS + 효과음(시작 시점에 배치) + BGM(루프, 저음량)을
  한 번의 ffmpeg 필터그래프로 섞는다.
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from . import tts
from .catalog import AUDIO_EXTS, Catalog
from .config import Settings, ffmpeg_bin, ffprobe_bin
from .fonts import load_font, text_width, wrap_text
from .planner import Segment, Timeline

BG_SCALE = 1.25  # 줌/팬 여유분

ACCENTS: dict[Optional[int], tuple[int, int, int]] = {
    None: (124, 77, 255),   # 인트로/아웃트로
    1: (255, 61, 96),
    2: (255, 138, 76),
    3: (255, 209, 84),
    4: (120, 205, 130),
    5: (84, 190, 240),
    6: (150, 160, 255),
    7: (240, 120, 220),
}
EXTRA_ACCENTS = [(255, 140, 120), (140, 220, 255), (200, 240, 130)]

ProgressFn = Callable[[float, str], None]


class RenderError(RuntimeError):
    pass


def _noop(_value: float, _stage: str) -> None:
    return None


# --------------------------------------------------------------------------- #
# 작은 그래픽 유틸
# --------------------------------------------------------------------------- #
def _vgrad(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    strip = Image.new("RGB", (1, height))
    pixels = strip.load()
    for y in range(height):
        ratio = y / max(1, height - 1)
        pixels[0, y] = (
            int(top[0] + (bottom[0] - top[0]) * ratio),
            int(top[1] + (bottom[1] - top[1]) * ratio),
            int(top[2] + (bottom[2] - top[2]) * ratio),
        )
    return strip.resize((width, height), Image.BILINEAR)


def _darken(color: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(c * factor))) for c in color)  # type: ignore[return-value]


def _cover(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """비율 유지하며 꽉 채우기(중앙 크롭)."""
    target_w, target_h = size
    ratio = max(target_w / image.width, target_h / image.height)
    new_size = (max(1, int(image.width * ratio + 0.5)), max(1, int(image.height * ratio + 0.5)))
    resized = image.resize(new_size, Image.LANCZOS)
    left = (resized.width - target_w) // 2
    top = (resized.height - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _contain(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    target_w, target_h = size
    ratio = min(target_w / image.width, target_h / image.height)
    new_size = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
    return image.resize(new_size, Image.LANCZOS)


def _vignette(size: tuple[int, int], strength: int = 190) -> Image.Image:
    """작게 계산 후 확대해 부드러운 비네트 마스크 생성."""
    small_w, small_h = 90, max(1, int(90 * size[1] / size[0]))
    mask = Image.new("L", (small_w, small_h), 0)
    pixels = mask.load()
    cx, cy = small_w / 2, small_h / 2
    max_dist = math.hypot(cx, cy)
    for y in range(small_h):
        for x in range(small_w):
            dist = math.hypot(x - cx, y - cy) / max_dist
            pixels[x, y] = int(min(1.0, max(0.0, (dist - 0.45) / 0.55)) ** 1.6 * strength)
    mask = mask.resize(size, Image.BICUBIC)
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(8)))
    return layer


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


def _with_alpha(image: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 0.999:
        return image
    copy = image.copy()
    channel = copy.getchannel("A").point(lambda v: int(v * max(0.0, alpha)))
    copy.putalpha(channel)
    return copy


# --------------------------------------------------------------------------- #
# 렌더러
# --------------------------------------------------------------------------- #
class VideoRenderer:
    def __init__(self, settings: Settings, catalog: Optional[Catalog] = None):
        self.settings = settings
        self.catalog = catalog or Catalog.load(settings)
        self.width = settings.width
        self.height = settings.height
        self.k = self.width / 1080.0          # 디자인 기준(1080x1920) 대비 배율
        self.bg_size = (int(self.width * BG_SCALE), int(self.height * BG_SCALE))
        self._vignette_cache: dict[tuple[int, int], Image.Image] = {}
        self._meme_cache: dict[str, Image.Image] = {}

    # ------------------------------------------------------------------ #
    # 공개 API
    # ------------------------------------------------------------------ #
    def render(self, timeline: Timeline, out_path: Path, progress: Optional[ProgressFn] = None) -> Path:
        progress = progress or _noop
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()

        progress(0.03, "나레이션 생성")
        warnings = tts.synthesize_segments(
            timeline.segments, self.settings,
            progress=lambda ratio, stage: progress(0.03 + 0.22 * ratio, stage),
        )
        timeline.notes.extend(warnings)

        # 컷 시작 시각 계산
        cursor = 0.0
        for segment in timeline.segments:
            segment.start = cursor
            cursor += segment.duration
        timeline.total_duration = cursor
        if cursor < 1.0:
            raise RenderError("영상 길이가 너무 짧습니다")

        progress(0.27, "컷 이미지 준비")
        layers = self._build_layers(timeline)

        progress(0.33, "오디오 믹스")
        with tempfile.TemporaryDirectory(dir=str(self.settings.cache_dir)) as tmpdir:
            audio_path = Path(tmpdir) / "mix.m4a"
            self._build_audio(timeline, audio_path)
            progress(0.38, "프레임 렌더 (ffmpeg)")
            self._encode(timeline, layers, audio_path, out_path, progress)

        timeline.notes.append(f"렌더 완료: {time.time() - started:.1f}초 소요")
        meta_path = out_path.with_suffix(".json")
        meta_path.write_text(
            json.dumps(timeline.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return out_path

    # ------------------------------------------------------------------ #
    # 이미지 레이어
    # ------------------------------------------------------------------ #
    def _accent(self, segment: Segment) -> tuple[int, int, int]:
        if segment.kind == "hook":
            return ACCENTS[None]
        if segment.kind == "outro":
            return (64, 224, 208)
        rank = segment.rank or 5
        if rank in ACCENTS:
            return ACCENTS[rank]  # type: ignore[return-value]
        return EXTRA_ACCENTS[rank % len(EXTRA_ACCENTS)]

    def _meme_image(self, name: Optional[str]) -> Optional[Image.Image]:
        if not name:
            return None
        path = Path(self.settings.memes_dir) / name
        if not path.exists():
            resolved = self.catalog.resolve_meme(name)
            if not resolved:
                return None
            path = Path(self.settings.memes_dir) / resolved
        key = str(path)
        if key in self._meme_cache:
            return self._meme_cache[key]
        try:
            image = Image.open(path)
            image.seek(0)
            image = image.convert("RGB")
        except Exception:
            return None
        self._meme_cache[key] = image
        return image

    def _background(self, segment: Segment, index: int, card_top: int = 0) -> Image.Image:
        accent = self._accent(segment)
        bg = _vgrad(self.bg_size, _darken(accent, 0.30), (6, 7, 14)).convert("RGBA")

        meme = self._meme_image(segment.meme)
        if meme is not None:
            small = _cover(meme, (self.bg_size[0] // 5, self.bg_size[1] // 5))
            blurred = small.filter(ImageFilter.GaussianBlur(5)).resize(self.bg_size, Image.BICUBIC)
            blurred = ImageEnhance.Brightness(blurred).enhance(0.34).convert("RGBA")
            bg.alpha_composite(blurred)
        else:
            # 밈이 없으면 큰 순위 숫자를 흐리게 깔아준다.
            text = f"{segment.rank}위" if segment.rank else (segment.name or "")
            if text:
                font = load_font(int(self.bg_size[0] * 0.42), path=self.settings.font_path)
                layer = Image.new("RGBA", self.bg_size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(layer)
                w = text_width(font, text)
                draw.text(((self.bg_size[0] - w) / 2, self.bg_size[1] * 0.24), text,
                          font=font, fill=(*accent, 46))
                bg.alpha_composite(layer)

        # 장식 원
        deco = Image.new("RGBA", self.bg_size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(deco)
        draw.ellipse((self.bg_size[0] * 0.62, -self.bg_size[0] * 0.25,
                      self.bg_size[0] * 1.25, self.bg_size[0] * 0.38),
                     fill=(*accent, 60))
        draw.ellipse((-self.bg_size[0] * 0.35, self.bg_size[1] * 0.62,
                      self.bg_size[0] * 0.35, self.bg_size[1] * 1.05),
                     fill=(*accent, 34))
        bg.alpha_composite(deco.filter(ImageFilter.GaussianBlur(30)))

        # 밈 카드
        if meme is not None:
            bg.alpha_composite(self._meme_card(meme, accent, card_top))

        # 비네트
        key = self.bg_size
        if key not in self._vignette_cache:
            self._vignette_cache[key] = _vignette(self.bg_size)
        bg.alpha_composite(self._vignette_cache[key])
        return bg.convert("RGB")

    def _meme_card(self, meme: Image.Image, accent: tuple[int, int, int], card_top: int = 0) -> Image.Image:
        scale = BG_SCALE * self.k
        card_w = int(self.width * 0.80 * BG_SCALE)
        top = int(card_top * BG_SCALE)
        # 자막 영역(≈0.76H)을 넘지 않게 카드 높이를 제한한다.
        card_h_max = min(int(self.height * 0.40 * BG_SCALE), int(self.height * 0.76 * BG_SCALE) - top)
        card_h_max = max(int(self.height * 0.18 * BG_SCALE), card_h_max)
        pad = int(24 * scale)
        inner = _contain(meme, (card_w - pad, card_h_max - pad))
        card_w = inner.width + pad
        card_h = inner.height + pad
        left = (self.bg_size[0] - card_w) // 2
        radius = int(26 * scale)

        layer = Image.new("RGBA", self.bg_size, (0, 0, 0, 0))
        # 그림자
        shadow = Image.new("RGBA", self.bg_size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            (left - int(8 * self.k), top + int(14 * self.k),
             left + card_w + int(8 * self.k), top + card_h + int(30 * self.k)),
            radius=int(34 * scale), fill=(0, 0, 0, 150),
        )
        layer.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(2, int(14 * scale)))))
        # 카드 배경 + 테두리
        card = Image.new("RGBA", (card_w, card_h), (250, 250, 252, 255))
        layer.paste(card, (left, top), _rounded_mask((card_w, card_h), radius))
        layer.paste(inner.convert("RGBA"), (left + pad // 2, top + pad // 2),
                    _rounded_mask((inner.width, inner.height), int(18 * scale)))
        draw = ImageDraw.Draw(layer)
        draw.rounded_rectangle((left, top, left + card_w, top + card_h),
                               radius=radius, outline=(*accent, 255), width=max(2, int(6 * scale)))
        return layer

    def _title_bar(self) -> tuple[Image.Image, int]:
        settings = self.settings
        k = self.k
        font_size = max(10, int(settings.title_size * k))
        font = load_font(font_size, path=settings.font_path)
        max_w = self.width - int(200 * k)
        lines = wrap_text(font, self._timeline_title, max_w, max_lines=2)
        line_h = int(font_size * 1.32)
        pad = int(26 * k)
        bar_h = pad * 2 + line_h * max(1, len(lines))
        left, top = int(56 * k), int(58 * k)
        bar_w = self.width - int(112 * k)
        radius = int(30 * k)

        layer = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        draw.rounded_rectangle((left, top + int(8 * k), left + bar_w, top + bar_h + int(8 * k)),
                               radius=radius, fill=(0, 0, 0, 110))
        draw.rounded_rectangle((left, top, left + bar_w, top + bar_h), radius=radius,
                               fill=(12, 14, 24, 200), outline=(255, 255, 255, 40),
                               width=max(1, int(2 * k)))
        # 왼쪽 액센트 바
        draw.rounded_rectangle((left + int(18 * k), top + pad, left + int(28 * k), top + bar_h - pad),
                               radius=int(6 * k), fill=(*self._title_accent, 255))
        text_x = left + int(48 * k)
        y = top + pad
        for line in lines:
            draw.text((text_x, y), line, font=font, fill=(255, 255, 255, 255))
            y += line_h
        return layer, top + bar_h

    def _badge(self, text: str, accent: tuple[int, int, int]) -> Image.Image:
        k = self.k
        size = max(12, int(self.settings.badge_size * k))
        font = load_font(size, path=self.settings.font_path)
        pad_x, pad_y = int(size * 0.62), int(size * 0.44)
        tw = text_width(font, text)
        box_w, box_h = tw + pad_x * 2, size + pad_y * 2
        shadow_off = max(2, int(12 * k))
        canvas = Image.new("RGBA", (box_w + shadow_off * 2, box_h + shadow_off * 2), (0, 0, 0, 0))

        shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            (shadow_off, shadow_off + int(6 * k), shadow_off + box_w, shadow_off + int(6 * k) + box_h),
            radius=box_h // 2, fill=(0, 0, 0, 160),
        )
        canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(2, int(10 * k)))))

        pill = _vgrad((box_w, box_h), _darken(accent, 1.18), _darken(accent, 0.72)).convert("RGBA")
        mask = _rounded_mask((box_w, box_h), box_h // 2)
        canvas.paste(pill, (shadow_off, shadow_off), mask)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((shadow_off, shadow_off, shadow_off + box_w, shadow_off + box_h),
                               radius=box_h // 2, outline=(10, 10, 14, 235),
                               width=max(2, int(size / 22)))
        draw.text((canvas.width / 2, shadow_off + box_h / 2), text, font=font,
                  anchor="mm", fill=(255, 255, 255, 255),
                  stroke_width=max(2, int(size / 30)), stroke_fill=(0, 0, 0, 220))
        return canvas

    def _name_chip(self, segment: Segment, accent: tuple[int, int, int]) -> Image.Image:
        k = self.k
        font_size = max(9, int(self.settings.title_size * 0.86 * k))
        font = load_font(font_size, path=self.settings.font_path)
        text = segment.name if segment.kind == "item" else ""
        if not text:
            return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        tw = text_width(font, text)
        pad_x, pad_y = int(30 * k), int(16 * k)
        box_w, box_h = tw + pad_x * 2, font_size + pad_y * 2
        layer = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        draw.rounded_rectangle((0, 0, box_w - 1, box_h - 1), radius=box_h // 2,
                               fill=(10, 12, 20, 190), outline=(*accent, 210), width=max(1, int(3 * k)))
        draw.text((pad_x, pad_y - int(2 * k)), text, font=font, fill=(255, 255, 255, 240))
        return layer

    def _caption_layer(self, segment: Segment, accent: tuple[int, int, int]) -> tuple[Image.Image, int, int]:
        """자막 텍스트만 잘라낸 (이미지, x, y)."""
        k = self.k
        font_size = max(12, int(self.settings.caption_size * k))
        max_w = int(self.width * 0.86)
        lines = wrap_text(load_font(font_size, path=self.settings.font_path), segment.caption, max_w, max_lines=2)
        while lines and any(text_width(load_font(font_size, path=self.settings.font_path), text_line) > max_w
                            for text_line in lines) and font_size > int(50 * k):
            font_size -= max(1, int(4 * k))
            lines = wrap_text(load_font(font_size, path=self.settings.font_path), segment.caption, max_w, max_lines=2)
        if not lines:
            return Image.new("RGBA", (1, 1), (0, 0, 0, 0)), 0, 0

        font = load_font(font_size, path=self.settings.font_path)
        line_h = int(font_size * 1.30)
        stroke = max(2, int(font_size // 7))
        block_w = max(text_width(font, line) for line in lines) + int(font_size * 0.9)
        block_h = line_h * len(lines) + int(font_size * 0.6)
        layer = Image.new("RGBA", (block_w, block_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)

        highlight = self._highlight_token(segment)
        y = int(font_size * 0.16)
        for line in lines:
            line_w = text_width(font, line)
            x = (block_w - line_w) / 2
            # 그림자
            draw.text((x, y + int(7 * k)), line, font=font, fill=(0, 0, 0, 190))
            if highlight and highlight in line and len(highlight) >= 2:
                before, _, after = line.partition(highlight)
                parts = [(before, (255, 255, 255, 255)), (highlight, (*accent, 255)), (after, (255, 255, 255, 255))]
                cursor = x
                for text, color in parts:
                    if not text:
                        continue
                    draw.text((cursor, y), text, font=font, fill=color,
                              stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
                    cursor += text_width(font, text)
            else:
                draw.text((x, y), line, font=font, fill=(255, 255, 255, 255),
                          stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
            y += line_h

        left = max(0, (self.width - block_w) // 2)
        top = int(self.height * 0.80) - (line_h * (2 - len(lines))) // 2
        return layer, left, top

    def _highlight_token(self, segment: Segment) -> Optional[str]:
        """자막에서 액센트 색으로 강조할 단어."""
        caption = segment.caption or ""
        candidates = []
        if segment.name and len(segment.name) <= 8:
            candidates.append(segment.name)
        candidates.extend(k for k in segment.keywords if len(k) <= 8)
        for candidate in candidates:
            if candidate and candidate in caption:
                return candidate
        return None

    def _build_layers(self, timeline: Timeline):
        self._timeline_title = timeline.title
        k = self.k
        layers = []
        for index, segment in enumerate(timeline.segments):
            accent = self._accent(segment)
            self._title_accent = accent
            title_layer, title_bottom = self._title_bar()

            badge_text = self._badge_text(segment, timeline.ranks)
            badge = self._badge(badge_text, accent)
            badge_y = title_bottom + int(24 * k)
            badge_pos = ((self.width - badge.width) // 2, badge_y)

            chip = self._name_chip(segment, accent)
            chip_y = badge_y + badge.height + int(10 * k)

            background = self._background(segment, index, chip_y + (chip.height if chip.width > 1 else 0)
                                          + int(34 * k))

            hud = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
            hud.alpha_composite(title_layer)
            if chip.width > 1:
                hud.alpha_composite(chip, ((self.width - chip.width) // 2, chip_y))
            # 하단 가독성 그라데이션 (1px 열로 만든 뒤 확대)
            h = int(self.height * 0.42)
            column = Image.new("RGBA", (1, h), (0, 0, 0, 0))
            column_pixels = column.load()
            for y in range(h):
                column_pixels[0, y] = (0, 0, 0, int(min(1.0, (y / h) ** 1.7) * 210))
            hud.alpha_composite(column.resize((self.width, h), Image.BILINEAR), (0, self.height - h))

            hud_full = hud.copy()
            hud_full.alpha_composite(badge, badge_pos)

            caption, cap_x, cap_y = self._caption_layer(segment, accent)
            layers.append({
                "segment": segment,
                "background": background,
                "hud": hud,
                "hud_full": hud_full,
                "badge": badge,
                "badge_pos": badge_pos,
                "caption": caption,
                "caption_pos": (cap_x, cap_y),
            })
        return layers

    def _badge_text(self, segment: Segment, ranks: int) -> str:
        if segment.kind == "hook":
            return f"TOP {ranks}"
        if segment.kind == "outro":
            return "끝"
        return f"{segment.rank}위"

    # ------------------------------------------------------------------ #
    # 모션
    # ------------------------------------------------------------------ #
    @staticmethod
    def _motion(effect: str, t: float) -> tuple[float, float, float]:
        """(zoom, dx, dy) — dx/dy 는 출력 픽셀 기준."""
        ease = t * t * (3 - 2 * t)
        if effect == "zoom_out":
            return 1.14 - 0.11 * ease, 0.0, 0.0
        if effect == "punch":
            pop = min(1.0, t / 0.30)
            zoom = 1.20 - 0.16 * (1 - (1 - pop) ** 2) + 0.03 * ease
            return zoom, 0.0, 0.0
        if effect == "shake":
            decay = math.exp(-3.2 * t)
            dx = math.sin(t * math.pi * 22) * 14 * decay
            dy = math.cos(t * math.pi * 17) * 10 * decay
            return 1.10, dx, dy
        if effect == "pan_left":
            return 1.13, -70 * (1 - 2 * ease), 0.0
        if effect == "pan_right":
            return 1.13, 70 * (1 - 2 * ease), 0.0
        if effect == "static":
            return 1.05, 0.0, 0.0
        # zoom_in (기본)
        return 1.03 + 0.11 * ease, 0.0, 0.0

    def _frame(self, layer: dict, t: float, seconds: float) -> Image.Image:
        segment: Segment = layer["segment"]
        zoom, dx, dy = self._motion(segment.effect, t)
        bg: Image.Image = layer["background"]
        bg_w, bg_h = bg.size

        crop_w = bg_w / zoom
        crop_h = bg_h / zoom
        cx = bg_w / 2 + dx * BG_SCALE
        cy = bg_h / 2 + dy * BG_SCALE
        left = max(0.0, min(bg_w - crop_w, cx - crop_w / 2))
        top = max(0.0, min(bg_h - crop_h, cy - crop_h / 2))

        frame = bg.crop((int(left), int(top), int(left + crop_w), int(top + crop_h)))
        frame = frame.resize((self.width, self.height), Image.BILINEAR).convert("RGBA")

        # 배지 등장 애니메이션
        if seconds < 0.22:
            pop = min(1.0, seconds / 0.22)
            scale = 0.74 + 0.30 * (1 - (1 - pop) ** 3)
            badge = layer["badge"]
            badge = badge.resize((max(1, int(badge.width * scale)), max(1, int(badge.height * scale))), Image.BILINEAR)
            badge = _with_alpha(badge, min(1.0, pop * 1.8))
            bx, by = layer["badge_pos"]
            frame.alpha_composite(layer["hud"])
            frame.alpha_composite(
                badge,
                (bx + (layer["badge"].width - badge.width) // 2,
                 by + (layer["badge"].height - badge.height) // 2),
            )
        else:
            frame.alpha_composite(layer["hud_full"])

        # 자막 등장 (살짝 떠오르며 페이드)
        caption = layer["caption"]
        if caption.width > 1:
            if seconds < 0.16:
                fade = seconds / 0.16
                offset = int(26 * (1 - fade))
                frame.alpha_composite(_with_alpha(caption, fade),
                                      (layer["caption_pos"][0], layer["caption_pos"][1] + offset))
            else:
                frame.alpha_composite(caption, layer["caption_pos"])
        return frame.convert("RGB")

    # ------------------------------------------------------------------ #
    # 인코딩
    # ------------------------------------------------------------------ #
    def _encode(self, timeline: Timeline, layers, audio_path: Path, out_path: Path, progress: ProgressFn) -> None:
        settings = self.settings
        fps = settings.fps
        frames_total = 0
        plan = []
        cursor_frames = 0
        for layer in layers:
            count = max(3, int(round(layer["segment"].duration * fps)))
            plan.append((layer, cursor_frames, count))
            cursor_frames += count
            frames_total += count

        log_path = Path(settings.cache_dir) / "ffmpeg-render.log"
        command = [
            ffmpeg_bin(), "-y", "-loglevel", "error", "-hide_banner",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{self.width}x{self.height}", "-r", str(fps), "-i", "pipe:0",
            "-i", str(audio_path),
            "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf),
            "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", "-shortest",
            "-threads", str(settings.threads),
            str(out_path),
        ]
        done = 0
        last_report = 0.0
        with open(log_path, "wb") as log:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
            assert process.stdin is not None
            try:
                for layer, start_frame, count in plan:
                    segment = layer["segment"]
                    for offset in range(count):
                        t = offset / max(1, count - 1)
                        seconds = offset / fps
                        frame = self._frame(layer, t, seconds)
                        process.stdin.write(frame.tobytes())
                        done += 1
                        if time.time() - last_report > 0.7:
                            last_report = time.time()
                            progress(0.40 + 0.55 * done / max(1, frames_total),
                                     f"프레임 {done}/{frames_total} ({segment.kind} {segment.rank or ''})")
                process.stdin.close()
            except BrokenPipeError:
                pass
            return_code = process.wait()
        if return_code != 0:
            tail = ""
            try:
                tail = log_path.read_text(errors="ignore")[-1200:]
            except OSError:
                pass
            raise RenderError(f"ffmpeg 인코딩 실패 (code {return_code}): {tail}")
        if not out_path.exists() or out_path.stat().st_size < 10_000:
            raise RenderError("출력 파일이 생성되지 않았습니다")
        progress(0.97, "마무리")

    # ------------------------------------------------------------------ #
    # 오디오
    # ------------------------------------------------------------------ #
    # 모든 오디오 링크는 스테레오/fltp 로 명시한다. ffmpeg 7.1+ 는 채널 레이아웃
    # 자동 추정을 기본으로 끄기 때문에(ffmpeg 9.0 의 aac `format_out` 처럼) 레이아웃이
    # 비어 있는 링크는 "Cannot select channel layout ..." 으로 협상에 실패한다.
    # 소스 체인과 최종 출력 체인 양쪽에 같은 변환을 넣고, 출력 인자에도 `-ac 2` 를 준다.
    AUDIO_FORMAT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"

    def _audio_command(self, timeline: Timeline, out_path: Path) -> list[str]:
        """믹스용 ffmpeg 명령을 만든다(실행은 `_build_audio`)."""
        settings = self.settings
        inputs: list[str] = []
        filters: list[str] = []
        mix_labels: list[str] = []
        index = 0
        seq = 0

        def label(prefix: str) -> str:
            """필터그래프 안에서 겹치지 않는 출력 라벨."""
            nonlocal seq
            seq += 1
            return f"{prefix}{seq}"

        for segment in timeline.segments:
            if not segment.audio_path:
                continue
            inputs += ["-i", segment.audio_path]
            delay_ms = int(round((segment.start + settings.voice_lead) * 1000))
            tag = label("v")
            filters.append(
                f"[{index}:a]{self.AUDIO_FORMAT},volume=1.0,"
                f"adelay={delay_ms}:all=1[{tag}]"
            )
            mix_labels.append(f"[{tag}]")
            index += 1

        # 효과음: 파일마다 입력은 한 번만 추가하고, 여러 컷이 같은 파일을 쓸 때는
        # `asplit` 으로 나눠 각자 지연/볼륨을 준다(한 입력 스트림을 여러 체인에서
        # 중복 소비하면 버전에 따라 필터그래프가 깨진다).
        sfx_uses: dict[str, list[Segment]] = {}
        for segment in timeline.segments:
            if not segment.sfx:
                continue
            path = Path(settings.sfx_dir) / segment.sfx
            if not path.exists():
                continue
            sfx_uses.setdefault(str(path), []).append(segment)

        for path_str, uses in sfx_uses.items():
            inputs += ["-i", path_str]
            stream = index
            index += 1
            if len(uses) == 1:
                sources = [f"[{stream}:a]"]
            else:
                split_tags = [label("x") for _ in uses]
                filters.append(
                    f"[{stream}:a]asplit={len(uses)}" + "".join(f"[{tag}]" for tag in split_tags)
                )
                sources = [f"[{tag}]" for tag in split_tags]
            for source, segment in zip(sources, uses):
                delay_ms = int(round((segment.start + 0.02) * 1000))
                tag = label("s")
                filters.append(
                    f"{source}{self.AUDIO_FORMAT},volume={settings.sfx_volume:.2f},"
                    f"adelay={delay_ms}:all=1[{tag}]"
                )
                mix_labels.append(f"[{tag}]")

        # BGM
        total = max(1.0, timeline.total_duration)
        bgm = self._find_bgm()
        if bgm is not None:
            inputs += ["-stream_loop", "-1", "-i", str(bgm)]
            stream = index
            index += 1
            fade_start = max(0.5, total - 1.4)
            filters.append(
                f"[{stream}:a]{self.AUDIO_FORMAT},"
                f"volume={settings.bgm_volume:.3f},afade=t=in:st=0:d=0.9,"
                f"afade=t=out:st={fade_start:.2f}:d=1.4[bgm]"
            )
            mix_labels.append("[bgm]")

        if not mix_labels:
            raise RenderError("오디오 소스가 없습니다")

        filters.append(
            "".join(mix_labels)
            + f"amix=inputs={len(mix_labels)}:normalize=0:dropout_transition=0,"
            + "alimiter=limit=0.95:level=0,"
            + "loudnorm=I=-14:TP=-1.5:LRA=11,"
            + self.AUDIO_FORMAT + "[aout]"
        )

        command = [ffmpeg_bin(), "-y", "-loglevel", "error", "-hide_banner"]
        command += inputs
        command += ["-filter_complex", ";".join(filters), "-map", "[aout]",
                    "-t", f"{total:.3f}", "-c:a", "aac", "-b:a", "160k",
                    "-ar", "48000", "-ac", "2", str(out_path)]
        return command

    def _build_audio(self, timeline: Timeline, out_path: Path) -> Path:
        command = self._audio_command(timeline, out_path)
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0 or not out_path.exists():
            raise RenderError(f"오디오 믹스 실패: {result.stderr[-800:]}")
        return out_path

    def _find_bgm(self) -> Optional[Path]:
        directory = Path(self.settings.bgm_dir)
        if not directory.exists():
            return None
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.suffix.lower() in AUDIO_EXTS:
                return path
        return None


# --------------------------------------------------------------------------- #
# 외부 도우미 (CLI/서버/테스트 공용)
# --------------------------------------------------------------------------- #
def render(timeline: Timeline, settings: Settings, out_path: Path,
           catalog: Optional[Catalog] = None, progress: Optional[ProgressFn] = None) -> Path:
    return VideoRenderer(settings, catalog).render(timeline, out_path, progress)


def probe_media(path: Path) -> dict:
    """ffprobe(없으면 ffmpeg -i 파싱)로 해상도/길이/오디오 유무 확인."""
    path = Path(path)
    info: dict = {"path": str(path), "exists": path.exists(), "size": path.stat().st_size if path.exists() else 0}
    probe = ffprobe_bin()
    if probe:
        result = subprocess.run(
            [probe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True,
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            data = {}
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if video:
            info["width"] = int(video.get("width") or 0)
            info["height"] = int(video.get("height") or 0)
            rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
            try:
                num, den = rate.split("/")
                info["fps"] = round(float(num) / float(den), 3)
            except (ValueError, ZeroDivisionError):
                info["fps"] = 0.0
            info["video_codec"] = video.get("codec_name")
        info["has_audio"] = audio is not None
        if audio:
            info["audio_codec"] = audio.get("codec_name")
        try:
            info["duration"] = round(float((data.get("format") or {}).get("duration") or 0), 3)
        except ValueError:
            info["duration"] = 0.0
        return info

    # ffprobe 없음 → ffmpeg -i stderr 파싱
    result = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True)
    text = result.stderr
    info["has_audio"] = "Audio:" in text
    for line in text.splitlines():
        if "Video:" in line and "x" in line:
            found_size = False
            for token in line.split(","):
                token = token.strip()
                head = token.split(" ")[0]
                if not found_size and "x" in head and head.replace("x", "").isdigit():
                    w, h = head.split("x")[:2]
                    info["width"], info["height"] = int(w), int(h)
                    found_size = True
                elif token.endswith("fps"):
                    try:
                        info["fps"] = round(float(token.replace("fps", "").strip()), 3)
                    except ValueError:
                        pass
        if line.strip().startswith("Duration:"):
            try:
                stamp = line.split("Duration:")[1].split(",")[0].strip()
                hh, mm, ss = stamp.split(":")
                info["duration"] = round(int(hh) * 3600 + int(mm) * 60 + float(ss), 3)
            except (ValueError, IndexError):
                pass
    return info


def extract_frame(video: Path, seconds: float, out_path: Path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [ffmpeg_bin(), "-y", "-loglevel", "error", "-ss", f"{seconds:.2f}", "-i", str(video),
         "-frames:v", "1", str(out_path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not out_path.exists():
        raise RenderError(f"프레임 추출 실패: {result.stderr[-300:]}")
    return out_path


def cleanup_old_outputs(output_dir: Path, keep: int = 30) -> list[Path]:
    """오래된 렌더 결과 정리 (디스크 10GB 환경 보호)."""
    output_dir = Path(output_dir)
    if not output_dir.exists():
        return []
    files = sorted(
        [p for p in output_dir.rglob("*.mp4") if p.is_file()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for path in files[keep:]:
        try:
            path.unlink()
            removed.append(path)
            meta = path.with_suffix(".json")
            if meta.exists():
                meta.unlink()
        except OSError:
            pass
    return removed
