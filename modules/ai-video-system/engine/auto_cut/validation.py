"""Fail fast with clear Simplified Chinese error messages."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from auto_cut.config import AppConfig
from auto_cut.media import list_products, load_product_assets
from auto_cut.models import Product


class ValidationError(RuntimeError):
    """User-facing validation failure."""


def require_ffmpeg() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise ValidationError(
            "未找到 " + " / ".join(missing) + "。请先安装 ffmpeg（需包含 ffprobe 与 libass）。"
        )


def _font_candidates(cfg: AppConfig) -> list[tuple[Path, str]]:
    """Configured path first, then bundled fonts, then common OS fonts."""
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    env_font = os.environ.get("AUTO_CUT_FONT_PATH") or os.environ.get("AI_VIDEO_FONT_PATH")
    bundled_dirs = [cfg.root / "fonts", cfg.root / "data" / "fonts"]
    candidates: list[tuple[Path, str]] = []
    if env_font:
        candidates.append((Path(env_font), Path(env_font).stem))
    candidates.append((Path(cfg.font_path), cfg.font_name))
    for bundled in bundled_dirs:
        if bundled.is_dir():
            for path in sorted(bundled.iterdir()):
                if path.suffix.lower() in {".ttf", ".ttc", ".otf", ".otc"}:
                    candidates.append((path, path.stem))
    candidates.extend(
        [
            (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"), "Noto Sans CJK JP"),
            (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), "Noto Sans CJK JP"),
            (Path("/usr/share/fonts/truetype/sand-box/google/DotGothic16/DotGothic16-Regular.ttf"), "DotGothic16"),
            (win_fonts / "YuGothB.ttc", "Yu Gothic"),
            (win_fonts / "YuGothM.ttc", "Yu Gothic"),
            (win_fonts / "meiryob.ttc", "Meiryo"),
            (win_fonts / "meiryo.ttc", "Meiryo"),
            (win_fonts / "msgothic.ttc", "MS Gothic"),
            (win_fonts / "msyhbd.ttc", "Microsoft YaHei"),
            (win_fonts / "msyh.ttc", "Microsoft YaHei"),
        ]
    )
    return candidates


def require_font(cfg: AppConfig) -> Path:
    seen: set[Path] = set()
    for path, font_name in _font_candidates(cfg):
        try:
            resolved = path.expanduser()
        except Exception:
            resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            cfg.font_path = resolved
            cfg.fonts_dir = resolved.parent
            if font_name:
                cfg.font_name = font_name
            return resolved
    raise ValidationError(
        f"找不到中日文（CJK）字体。请在 config.yaml 的 subtitles.font_path 指定可用字体"
        f"（例如微软雅黑、Noto Sans CJK、Yu Gothic），当前路径：{cfg.font_path}"
    )


def require_products_dir(cfg: AppConfig) -> None:
    if not cfg.products_dir.is_dir():
        raise ValidationError(
            f"未找到产品目录：{cfg.products_dir}。请先运行 python -m auto_cut init。"
        )


def require_product(cfg: AppConfig, product_id: str) -> Product:
    require_products_dir(cfg)
    found = list_products(cfg, product_id)
    if not found:
        raise ValidationError(
            f"未找到产品「{product_id}」。请确认 {cfg.products_dir}/<id>/product.yaml 存在。"
        )
    return found[0]


def require_product_assets(product: Product, allow_images_only: bool = True) -> list:
    assets = load_product_assets(product, probe=True)
    videos = [a for a in assets if a.kind == "video"]
    images = [a for a in assets if a.kind == "image"]
    if videos:
        return assets
    if allow_images_only and images:
        return assets
    raise ValidationError(
        f"产品「{product.id}」（{product.name_zh}）没有可用素材。"
        f"请把视频放到 {product.folder}/clips/，或把图片放到 {product.folder}/images/。"
    )


def require_bgm_library(tracks: list, path: Path) -> None:
    if not tracks:
        raise ValidationError(
            f"商业 BGM 库为空。请在 {path.parent} 放入音频文件，并更新 {path} 中的 tracks 列表。"
            "也可先运行 python -m auto_cut demo 生成本地占位曲（仅供流程演示）。"
        )


def collect_warnings(cfg: AppConfig) -> list[str]:
    """Non-fatal checks used by `validate` for a full report."""
    warnings: list[str] = []
    products = list_products(cfg)
    if not products:
        warnings.append(f"产品目录为空：{cfg.products_dir}")
    for product in products:
        try:
            require_product_assets(product, allow_images_only=True)
        except ValidationError as exc:
            warnings.append(str(exc))
    return warnings
