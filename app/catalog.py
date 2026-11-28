"""밈/효과음 라이브러리 카탈로그.

`memes/`·`sfx/` 폴더를 스캔하고, 태그·설명이 담긴 `catalog.json` 을 읽고 갱신한다.
LLM 은 이 카탈로그의 **파일명**을 골라서 타임라인을 만들기 때문에, 파일명과
태그가 곧 프롬프트의 재료가 된다. 사용자가 파일을 추가하면 태그는 파일명에서
자동 추론되고, `catalog.json` 을 직접 편집해 더 정확한 태그를 줄 수 있다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .assets import generate_all, meme_meta, sfx_meta

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac"}
CATALOG_FILENAME = "catalog.json"

_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣]+")


def infer_tags(filename: str) -> list[str]:
    stem = Path(filename).stem
    tokens = [t.lower() for t in _TOKEN_RE.findall(stem)]
    tags = []
    if stem:
        tags.append(stem.lower())
    for token in tokens:
        if token not in tags:
            tags.append(token)
    return tags


@dataclass
class Catalog:
    memes_dir: Path
    sfx_dir: Path
    path: Path
    data: dict = field(default_factory=lambda: {"version": 1, "memes": {}, "sfx": {}})

    # ------------------------------------------------------------------ #
    # 로딩/저장
    # ------------------------------------------------------------------ #
    @classmethod
    def load(cls, settings, create_samples: bool = True, save: bool = True) -> "Catalog":
        memes_dir = Path(settings.memes_dir)
        sfx_dir = Path(settings.sfx_dir)
        memes_dir.mkdir(parents=True, exist_ok=True)
        sfx_dir.mkdir(parents=True, exist_ok=True)
        bgm_dir = Path(getattr(settings, "bgm_dir", memes_dir.parent / "bgm"))
        if create_samples:
            generate_all(memes_dir, sfx_dir, bgm_dir)

        path = memes_dir.parent / CATALOG_FILENAME
        data: dict = {"version": 1, "memes": {}, "sfx": {}}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data["memes"] = dict(raw.get("memes") or {})
                    data["sfx"] = dict(raw.get("sfx") or {})
            except (json.JSONDecodeError, OSError):
                # 깨진 카탈로그는 버리고 새로 만든다 (원본은 .bak 으로 보존)
                try:
                    path.replace(path.with_suffix(".json.bak"))
                except OSError:
                    pass

        catalog = cls(memes_dir=memes_dir, sfx_dir=sfx_dir, path=path, data=data)
        defaults_memes = meme_meta()
        defaults_sfx = sfx_meta()

        def sync(section: str, directory: Path, exts: set[str], defaults: dict) -> bool:
            existing = {p.name for p in directory.iterdir() if p.is_file() and p.suffix.lower() in exts}
            table: dict = catalog.data[section]
            changed = False
            for name in sorted(existing - set(table)):
                meta = defaults.get(name) or {}
                table[name] = {
                    "tags": list(meta.get("tags") or infer_tags(name)),
                    "desc": meta.get("desc") or f"{Path(name).stem} (사용자 추가 파일)",
                }
                changed = True
            for name in sorted(set(table) - existing):
                table.pop(name, None)
                changed = True
            return changed

        changed = sync("memes", memes_dir, IMAGE_EXTS, defaults_memes)
        changed |= sync("sfx", sfx_dir, AUDIO_EXTS, defaults_sfx)
        if save and (changed or not path.exists()):
            catalog.save()
        return catalog

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def refresh(self) -> "Catalog":
        return Catalog.load(
            _SimpleSettings(self.memes_dir, self.sfx_dir, self.path.parent / "bgm"),
            create_samples=True,
            save=True,
        )

    # ------------------------------------------------------------------ #
    # 조회
    # ------------------------------------------------------------------ #
    @property
    def memes(self) -> list[str]:
        return sorted(self.data.get("memes", {}))

    @property
    def sfx(self) -> list[str]:
        return sorted(self.data.get("sfx", {}))

    def tags(self, section: str, name: str) -> list[str]:
        entry = self.data.get(section, {}).get(name) or {}
        return list(entry.get("tags") or [])

    def desc(self, section: str, name: str) -> str:
        entry = self.data.get(section, {}).get(name) or {}
        return str(entry.get("desc") or "")

    def prompt_block(self, section: str, limit_memes: int = 60, limit_sfx: int = 40) -> str:
        table = self.data.get(section, {})
        lines = []
        limit = limit_memes if section == "memes" else limit_sfx
        for name in sorted(table)[:limit]:
            entry = table[name]
            tags = ", ".join(entry.get("tags") or []) or "-"
            desc = entry.get("desc") or ""
            lines.append(f"- {name} | 태그: {tags} | {desc}".rstrip())
        return "\n".join(lines) if lines else "- (없음)"

    def stats(self) -> dict:
        return {
            "memes": len(self.memes),
            "sfx": len(self.sfx),
            "catalog_path": str(self.path),
            "meme_files": [
                {"name": name, "tags": self.tags("memes", name), "desc": self.desc("memes", name)}
                for name in self.memes
            ],
            "sfx_files": [
                {"name": name, "tags": self.tags("sfx", name), "desc": self.desc("sfx", name)}
                for name in self.sfx
            ],
        }

    # ------------------------------------------------------------------ #
    # 매칭 (LLM 이 살짝 틀린 이름을 줘도 최대한 살린다)
    # ------------------------------------------------------------------ #
    def resolve(self, section: str, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        names = self.memes if section == "memes" else self.sfx
        if not names:
            return None
        raw = str(value).strip().strip('"\'')
        if raw in names:
            return raw

        base = Path(raw).name
        by_lower = {n.lower(): n for n in names}
        if base.lower() in by_lower:
            return by_lower[base.lower()]

        stem = Path(base).stem.lower()
        for name in names:
            if Path(name).stem.lower() == stem:
                return name

        # 태그 매칭 (정확 → 부분)
        needle = raw.lower()
        for name in names:
            tags = [t.lower() for t in self.tags(section, name)]
            if needle in tags:
                return name
        for name in names:
            tags = [t.lower() for t in self.tags(section, name)]
            if any(needle in tag or tag in needle for tag in tags):
                return name
        for name in names:
            if needle in name.lower() or stem in name.lower():
                return name
        return None

    def resolve_meme(self, value: Optional[str]) -> Optional[str]:
        return self.resolve("memes", value)

    def resolve_sfx(self, value: Optional[str]) -> Optional[str]:
        return self.resolve("sfx", value)

    # ------------------------------------------------------------------ #
    # 편집
    # ------------------------------------------------------------------ #
    def add_file(self, section: str, filename: str, tags: Optional[list[str]] = None, desc: str = "") -> dict:
        table = self.data.setdefault(section, {})
        table[filename] = {
            "tags": tags or infer_tags(filename),
            "desc": desc or f"{Path(filename).stem} (직접 추가)",
        }
        self.save()
        return table[filename]

    def update_meta(self, section: str, filename: str, tags: Optional[list[str]] = None, desc: Optional[str] = None) -> dict:
        table = self.data.setdefault(section, {})
        entry = table.setdefault(filename, {"tags": [], "desc": ""})
        if tags is not None:
            entry["tags"] = tags
        if desc is not None:
            entry["desc"] = desc
        self.save()
        return entry

    def remove_file(self, section: str, filename: str, delete: bool = True) -> bool:
        table = self.data.setdefault(section, {})
        existed = filename in table
        table.pop(filename, None)
        self.save()
        if delete:
            directory = self.memes_dir if section == "memes" else self.sfx_dir
            target = directory / filename
            if target.exists():
                target.unlink()
        return existed


@dataclass
class _SimpleSettings:
    memes_dir: Path
    sfx_dir: Path
    bgm_dir: Path
