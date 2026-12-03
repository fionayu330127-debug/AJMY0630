"""Discover products, probe media, and parse clip tags from filenames / yaml."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import yaml

from auto_cut.config import AppConfig
from auto_cut.models import (
    IMAGE_EXTS,
    SHOT_TYPES,
    VIDEO_EXTS,
    MediaAsset,
    Product,
    normalize_tags,
)

_SPLIT_RE = re.compile(r"[-_.\s]+")


class MediaError(RuntimeError):
    pass


def run_ffprobe(path: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except FileNotFoundError as exc:
        raise MediaError("未找到 ffprobe，请先安装 ffmpeg。") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip() or "未知错误"
        raise MediaError(f"读取媒体信息失败：{path} — {err}")
    return json.loads(proc.stdout or "{}")


def probe_media(path: Path) -> tuple[float, int, int]:
    info = run_ffprobe(path)
    duration = 0.0
    fmt = info.get("format") or {}
    if fmt.get("duration"):
        try:
            duration = float(fmt["duration"])
        except (TypeError, ValueError):
            duration = 0.0
    width = height = 0
    for stream in info.get("streams") or []:
        if stream.get("codec_type") == "video":
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            if not duration and stream.get("duration"):
                try:
                    duration = float(stream["duration"])
                except (TypeError, ValueError):
                    pass
            break
    return duration, width, height


def parse_filename_tags(name: str) -> tuple[str, list[str]]:
    stem = Path(name).stem.lower()
    tokens = [t for t in _SPLIT_RE.split(stem) if t]
    tags: list[str] = []
    shot = "product"
    for token in tokens:
        if token in SHOT_TYPES:
            tags.append(token)
            if shot == "product" or token != "product":
                # first specific shot type wins; "product" is the default fallback
                if token != "product" and shot == "product":
                    shot = token
                elif shot == "product":
                    shot = token
        else:
            # keep meaningful keyword tokens as tags (skip pure numbers / trailing index)
            if not token.isdigit() and len(token) >= 2:
                tags.append(token)
    # If several shot types appear (hook_closeup_01), first one is shot_type, all are tags
    for token in tokens:
        if token in SHOT_TYPES:
            shot = token
            break
    return shot, normalize_tags(tags)


def load_product_yaml(path: Path) -> Product:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise MediaError(f"产品配置格式无效：{path}")
    pid = str(data.get("id") or path.parent.name).strip()
    name = str(data.get("name") or pid).strip()
    name_zh = str(data.get("name_zh") or name).strip()
    duration = data.get("duration_sec") or data.get("duration")
    return Product(
        id=pid,
        name=name,
        name_zh=name_zh,
        category=str(data.get("category") or "hulahoop"),
        selling_points=[str(x).strip() for x in (data.get("selling_points") or []) if str(x).strip()],
        tags=normalize_tags(data.get("tags") or []),
        mood=str(data.get("mood") or "energetic").strip().lower(),
        duration_sec=float(duration) if duration else None,
        aspect=str(data["aspect"]) if data.get("aspect") else None,
        folder=path.parent.resolve(),
        extra={k: v for k, v in data.items() if k not in {
            "id", "name", "name_zh", "category", "selling_points", "tags",
            "mood", "duration_sec", "duration", "aspect",
        }},
    )


def list_products(cfg: AppConfig, product_id: str | None = None) -> list[Product]:
    root = cfg.products_dir
    if not root.is_dir():
        return []
    products: list[Product] = []
    for yaml_path in sorted(root.glob("*/product.yaml")):
        product = load_product_yaml(yaml_path)
        if product_id and product.id != product_id and yaml_path.parent.name != product_id:
            continue
        products.append(product)
    return products


def _load_sidecar_entries(sidecar: Path) -> list[dict]:
    if not sidecar.is_file():
        return []
    data = yaml.safe_load(sidecar.read_text(encoding="utf-8")) or {}
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("clips", "images", "items", "files"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
    return []


def _asset_from_entry(folder: Path, entry: dict, default_kind: str) -> MediaAsset | None:
    rel = entry.get("file") or entry.get("path") or entry.get("name")
    if not rel:
        return None
    path = Path(rel)
    if not path.is_absolute():
        # clips.yaml lives beside clips/ or inside product folder
        candidates = [
            folder / path,
            folder / "clips" / path,
            folder / "images" / path,
        ]
        path = next((c for c in candidates if c.exists()), folder / path)
    if not path.exists():
        return None
    ext = path.suffix.lower()
    kind = default_kind
    if ext in VIDEO_EXTS:
        kind = "video"
    elif ext in IMAGE_EXTS:
        kind = "image"
    fn_shot, fn_tags = parse_filename_tags(path.name)
    shot = str(entry.get("shot_type") or entry.get("shot") or fn_shot).lower()
    tags = normalize_tags(list(entry.get("tags") or []) + fn_tags + [shot])
    duration = float(entry.get("duration_sec") or entry.get("duration") or 0.0)
    return MediaAsset(
        path=path.resolve(),
        kind=kind,
        shot_type=shot if shot in SHOT_TYPES else fn_shot,
        tags=tags,
        duration_sec=duration,
        source="clips.yaml" if kind == "video" else "images.yaml",
    )


def load_product_assets(product: Product, probe: bool = True) -> list[MediaAsset]:
    folder = product.folder
    assets: list[MediaAsset] = []
    seen: set[Path] = set()

    for sidecar_name, kind, sub in (
        ("clips.yaml", "video", "clips"),
        ("images.yaml", "image", "images"),
    ):
        for entry in _load_sidecar_entries(folder / sidecar_name):
            asset = _asset_from_entry(folder, entry, kind)
            if asset and asset.path not in seen:
                assets.append(asset)
                seen.add(asset.path)

    for sub, kind, exts in (
        ("clips", "video", VIDEO_EXTS),
        ("images", "image", IMAGE_EXTS),
    ):
        media_dir = folder / sub
        if not media_dir.is_dir():
            continue
        for path in sorted(media_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in exts:
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            shot, tags = parse_filename_tags(path.name)
            assets.append(
                MediaAsset(
                    path=resolved,
                    kind=kind,
                    shot_type=shot,
                    tags=tags,
                    source="filename",
                )
            )
            seen.add(resolved)

    if probe:
        for asset in assets:
            try:
                duration, width, height = probe_media(asset.path)
            except MediaError:
                duration, width, height = 0.0, 0, 0
            if asset.kind == "image":
                # stills have no inherent play duration; leave 0 unless yaml set it
                if not asset.duration_sec:
                    asset.duration_sec = 0.0
            elif duration and not asset.duration_sec:
                asset.duration_sec = duration
            elif duration:
                asset.duration_sec = duration  # trust probe over stale yaml
            asset.width = width
            asset.height = height
    return assets
