"""Load config.yaml and resolve project paths."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from auto_cut.transitions import DEFAULT_FADE_SEC, DEFAULT_TRANSITION_TYPE, normalize_transition_type


DEFAULT_FONT_PATH = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
DEFAULT_FONTS_DIR = "/usr/share/fonts/opentype/noto"
DEFAULT_FONT_NAME = "Noto Sans CJK JP"


def find_project_root(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("AUTO_CUT_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "config.yaml").is_file():
        return cwd
    # When invoked as python /path/to/main.py from another cwd
    here = Path(__file__).resolve().parent.parent
    if (here / "config.yaml").is_file():
        return here
    return cwd


def _deep_get(data: dict, *keys: str, default: Any = None) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


@dataclass
class AppConfig:
    root: Path
    raw: dict = field(default_factory=dict)

    # output
    width: int = 1080
    height: int = 1920
    fps: int = 30
    target_duration_sec: float = 15.0
    aspect: str = "9:16"
    video_codec: str = "libx264"
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    crf: int = 20
    preset: str = "veryfast"
    pix_fmt: str = "yuv420p"
    movflags: str = "+faststart"

    # subtitles
    font_name: str = DEFAULT_FONT_NAME
    font_path: Path = Path(DEFAULT_FONT_PATH)
    fonts_dir: Path = Path(DEFAULT_FONTS_DIR)
    font_size: int = 72
    outline: int = 6
    shadow: int = 2
    bold: bool = True
    alignment: int = 2
    margin_v: int = 200
    margin_l: int = 80
    margin_r: int = 80
    primary_color: str = "&H00FFFFFF"
    outline_color: str = "&H00101010"
    back_color: str = "&H80000000"
    max_chars_per_line: int = 12
    max_lines: int = 3
    min_font_size: int = 48
    # Default cover: detect subtitle-like glyphs and inpaint the background.
    # "band" keeps the older lower-third blur+darken as a manual fallback.
    cover_mode: str = "inpaint"  # inpaint | band
    cover_search_top_frac: float = 0.04
    cover_min_center_frac: float = 0.0
    cover_cluster_span_frac: float = 0.14
    cover_overlay_score_min: float = 1.2
    cover_dilate_px: int = 7
    cover_inpaint_radius: int = 5
    cover_temporal_window: int = 3
    # Kept for cover_mode=band only:
    cover_bottom_frac: float = 0.34
    cover_min_frac: float = 0.18
    cover_darken: float = 0.42

    # bgm
    bgm_volume: float = 0.22
    bgm_fade_in_sec: float = 0.4
    bgm_fade_out_sec: float = 1.0
    require_commercial_use: bool = True

    # narration (edge-tts Japanese neural voices; default off)
    narration_female_voice: str = "ja-JP-NanamiNeural"
    narration_male_voice: str = "ja-JP-KeitaNeural"
    narration_voice_volume: float = 1.0
    # Constant BGM gain while narrating (voice stays at narration_voice_volume).
    # 0.18 vs 1.0 is about -14.9 dB; BGM stays at this level for the whole video.
    narration_bgm_volume: float = 0.18
    narration_max_rate_pct: float = 20.0
    narration_tail_pad_sec: float = 0.25
    narration_timeout_sec: float = 45.0

    # matching
    prefer_shot_type: bool = True
    duration_tolerance_sec: float = 2.0
    diversity_penalty: float = 0.7
    min_clip_duration_sec: float = 0.8
    allow_images_if_needed: bool = True

    # transitions: auto (default) decides per junction; cut / fade force all.
    transition_type: str = DEFAULT_TRANSITION_TYPE
    fade_sec: float = DEFAULT_FADE_SEC

    # paths
    products_dir: Path = Path("data/products")
    bgm_dir: Path = Path("data/bgm")
    bgm_catalog: Path = Path("data/bgm/catalog.yaml")
    copy_dir: Path = Path("data/copy")
    output_dir: Path = Path("output")
    library_dir: Path = Path("data/library")

    # llm hook
    llm_enabled: bool = False
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_sec: int = 60

    def resolve(self, path: str | Path) -> Path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self.root / p
        return p.resolve()


def load_config(root: str | Path | None = None, config_path: str | Path | None = None) -> AppConfig:
    project_root = find_project_root(root)
    cfg_file = Path(config_path).expanduser() if config_path else project_root / "config.yaml"
    if not cfg_file.is_absolute():
        cfg_file = (project_root / cfg_file).resolve()
    raw: dict = {}
    if cfg_file.is_file():
        raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
    else:
        raw = {}

    cfg = AppConfig(root=project_root, raw=raw)

    cfg.width = int(_deep_get(raw, "output", "width", default=cfg.width))
    cfg.height = int(_deep_get(raw, "output", "height", default=cfg.height))
    cfg.fps = int(_deep_get(raw, "output", "fps", default=cfg.fps))
    cfg.target_duration_sec = float(
        _deep_get(raw, "output", "target_duration_sec", default=cfg.target_duration_sec)
    )
    cfg.aspect = str(_deep_get(raw, "output", "aspect", default=cfg.aspect))
    cfg.video_codec = str(_deep_get(raw, "output", "video_codec", default=cfg.video_codec))
    cfg.audio_codec = str(_deep_get(raw, "output", "audio_codec", default=cfg.audio_codec))
    cfg.audio_bitrate = str(_deep_get(raw, "output", "audio_bitrate", default=cfg.audio_bitrate))
    cfg.crf = int(_deep_get(raw, "output", "crf", default=cfg.crf))
    cfg.preset = str(_deep_get(raw, "output", "preset", default=cfg.preset))
    cfg.pix_fmt = str(_deep_get(raw, "output", "pix_fmt", default=cfg.pix_fmt))
    cfg.movflags = str(_deep_get(raw, "output", "movflags", default=cfg.movflags))

    cfg.font_name = str(_deep_get(raw, "subtitles", "font_name", default=cfg.font_name))
    cfg.font_path = cfg.resolve(_deep_get(raw, "subtitles", "font_path", default=str(cfg.font_path)))
    cfg.fonts_dir = cfg.resolve(_deep_get(raw, "subtitles", "fonts_dir", default=str(cfg.fonts_dir)))
    cfg.font_size = int(_deep_get(raw, "subtitles", "font_size", default=cfg.font_size))
    cfg.outline = int(_deep_get(raw, "subtitles", "outline", default=cfg.outline))
    cfg.shadow = int(_deep_get(raw, "subtitles", "shadow", default=cfg.shadow))
    cfg.bold = bool(_deep_get(raw, "subtitles", "bold", default=cfg.bold))
    cfg.alignment = int(_deep_get(raw, "subtitles", "alignment", default=cfg.alignment))
    cfg.margin_v = int(_deep_get(raw, "subtitles", "margin_v", default=cfg.margin_v))
    cfg.margin_l = int(_deep_get(raw, "subtitles", "margin_l", default=cfg.margin_l))
    cfg.margin_r = int(_deep_get(raw, "subtitles", "margin_r", default=cfg.margin_r))
    cfg.primary_color = str(_deep_get(raw, "subtitles", "primary_color", default=cfg.primary_color))
    cfg.outline_color = str(_deep_get(raw, "subtitles", "outline_color", default=cfg.outline_color))
    cfg.back_color = str(_deep_get(raw, "subtitles", "back_color", default=cfg.back_color))
    cfg.max_chars_per_line = int(
        _deep_get(raw, "subtitles", "max_chars_per_line", default=cfg.max_chars_per_line)
    )
    cfg.max_lines = int(_deep_get(raw, "subtitles", "max_lines", default=cfg.max_lines))
    cfg.min_font_size = int(_deep_get(raw, "subtitles", "min_font_size", default=cfg.min_font_size))
    cfg.cover_mode = str(_deep_get(raw, "subtitles", "cover_mode", default=cfg.cover_mode) or "inpaint")
    cfg.cover_search_top_frac = float(
        _deep_get(raw, "subtitles", "cover_search_top_frac", default=cfg.cover_search_top_frac)
    )
    cfg.cover_min_center_frac = float(
        _deep_get(raw, "subtitles", "cover_min_center_frac", default=cfg.cover_min_center_frac)
    )
    cfg.cover_cluster_span_frac = float(
        _deep_get(raw, "subtitles", "cover_cluster_span_frac", default=cfg.cover_cluster_span_frac)
    )
    cfg.cover_dilate_px = int(_deep_get(raw, "subtitles", "cover_dilate_px", default=cfg.cover_dilate_px))
    cfg.cover_inpaint_radius = int(
        _deep_get(raw, "subtitles", "cover_inpaint_radius", default=cfg.cover_inpaint_radius)
    )
    cfg.cover_temporal_window = int(
        _deep_get(raw, "subtitles", "cover_temporal_window", default=cfg.cover_temporal_window)
    )
    cfg.cover_bottom_frac = float(
        _deep_get(raw, "subtitles", "cover_bottom_frac", default=cfg.cover_bottom_frac)
    )
    cfg.cover_min_frac = float(
        _deep_get(raw, "subtitles", "cover_min_frac", default=cfg.cover_min_frac)
    )
    cfg.cover_darken = float(_deep_get(raw, "subtitles", "cover_darken", default=cfg.cover_darken))

    cfg.bgm_volume = float(_deep_get(raw, "bgm", "volume", default=cfg.bgm_volume))
    cfg.bgm_fade_in_sec = float(_deep_get(raw, "bgm", "fade_in_sec", default=cfg.bgm_fade_in_sec))
    cfg.bgm_fade_out_sec = float(_deep_get(raw, "bgm", "fade_out_sec", default=cfg.bgm_fade_out_sec))
    cfg.require_commercial_use = bool(
        _deep_get(raw, "bgm", "require_commercial_use", default=cfg.require_commercial_use)
    )
    cfg.narration_female_voice = str(
        _deep_get(raw, "narration", "female_voice", default=cfg.narration_female_voice)
    )
    cfg.narration_male_voice = str(
        _deep_get(raw, "narration", "male_voice", default=cfg.narration_male_voice)
    )
    cfg.narration_voice_volume = float(
        _deep_get(raw, "narration", "voice_volume", default=cfg.narration_voice_volume)
    )
    cfg.narration_bgm_volume = float(
        _deep_get(raw, "narration", "bgm_volume", default=cfg.narration_bgm_volume)
    )
    cfg.narration_max_rate_pct = float(
        _deep_get(raw, "narration", "max_rate_pct", default=cfg.narration_max_rate_pct)
    )
    cfg.narration_tail_pad_sec = float(
        _deep_get(raw, "narration", "tail_pad_sec", default=cfg.narration_tail_pad_sec)
    )
    cfg.narration_timeout_sec = float(
        _deep_get(raw, "narration", "timeout_sec", default=cfg.narration_timeout_sec)
    )

    cfg.prefer_shot_type = bool(
        _deep_get(raw, "matching", "prefer_shot_type", default=cfg.prefer_shot_type)
    )
    cfg.duration_tolerance_sec = float(
        _deep_get(raw, "matching", "duration_tolerance_sec", default=cfg.duration_tolerance_sec)
    )
    cfg.diversity_penalty = float(
        _deep_get(raw, "matching", "diversity_penalty", default=cfg.diversity_penalty)
    )
    cfg.min_clip_duration_sec = float(
        _deep_get(raw, "matching", "min_clip_duration_sec", default=cfg.min_clip_duration_sec)
    )
    cfg.allow_images_if_needed = bool(
        _deep_get(raw, "matching", "allow_images_if_needed", default=cfg.allow_images_if_needed)
    )

    cfg.transition_type = normalize_transition_type(
        _deep_get(raw, "transitions", "type", default=cfg.transition_type)
    )
    cfg.fade_sec = float(_deep_get(raw, "transitions", "fade_sec", default=cfg.fade_sec))

    cfg.products_dir = cfg.resolve(_deep_get(raw, "paths", "products", default="data/products"))
    cfg.bgm_dir = cfg.resolve(_deep_get(raw, "paths", "bgm", default="data/bgm"))
    cfg.bgm_catalog = cfg.resolve(
        _deep_get(raw, "paths", "bgm_catalog", default="data/bgm/catalog.yaml")
    )
    cfg.copy_dir = cfg.resolve(_deep_get(raw, "paths", "copy", default="data/copy"))
    cfg.output_dir = cfg.resolve(_deep_get(raw, "paths", "output", default="output"))
    cfg.library_dir = cfg.resolve(_deep_get(raw, "paths", "library", default="data/library"))

    cfg.llm_enabled = bool(_deep_get(raw, "llm", "enabled", default=False))
    cfg.llm_api_key = str(
        os.environ.get("AUTO_CUT_LLM_API_KEY")
        or os.environ.get("OPENAI_TEXT_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or _deep_get(raw, "llm", "api_key", default="")
        or ""
    )
    cfg.llm_base_url = str(
        os.environ.get("AUTO_CUT_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or _deep_get(raw, "llm", "base_url", default=cfg.llm_base_url)
    )
    cfg.llm_model = str(
        os.environ.get("AUTO_CUT_LLM_MODEL")
        or os.environ.get("OPENAI_TEXT_MODEL")
        or _deep_get(raw, "llm", "model", default=cfg.llm_model)
    )
    cfg.llm_timeout_sec = int(_deep_get(raw, "llm", "timeout_sec", default=cfg.llm_timeout_sec))
    return cfg
