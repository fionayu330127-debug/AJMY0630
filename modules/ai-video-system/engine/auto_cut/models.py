"""Core data models for products, media, scripts, BGM and match plans."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Iterable


SHOT_TYPES = (
    "hook",
    "closeup",
    "unbox",
    "demo",
    "lifestyle",
    "cta",
    "product",
    "feature",
    "pack",
    "beforeafter",
)

SEGMENT_ROLES = ("hook", "benefit", "demo", "cta")

# Role -> preferred shot types (ordered)
ROLE_SHOT_PREF = {
    "hook": ("hook", "closeup", "product", "lifestyle"),
    "benefit": ("feature", "closeup", "product", "lifestyle"),
    "demo": ("demo", "lifestyle", "feature", "product"),
    "cta": ("cta", "pack", "product", "unbox", "closeup"),
}

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def to_plain(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: to_plain(v) for k, v in asdict(obj).items()}
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


@dataclass
class Product:
    id: str
    name: str
    name_zh: str
    category: str = "hulahoop"
    selling_points: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    mood: str = "energetic"
    duration_sec: float | None = None
    aspect: str | None = None
    folder: Path = Path(".")
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MediaAsset:
    path: Path
    kind: str  # video | image
    shot_type: str = "product"
    tags: list[str] = field(default_factory=list)
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    source: str = "filename"  # filename | clips.yaml | images.yaml
    name: str = ""  # library display name; used for keyword matching

    @property
    def file(self) -> str:
        return self.path.name


@dataclass
class ScriptSegment:
    role: str
    text: str
    duration_sec: float
    visual_tags: list[str] = field(default_factory=list)


@dataclass
class Script:
    id: str
    product_id: str
    title: str = ""
    mood: str = "energetic"
    language: str = "ja"
    template_id: str = ""
    target_duration_sec: float = 15.0
    tags: list[str] = field(default_factory=list)
    segments: list[ScriptSegment] = field(default_factory=list)

    @property
    def total_duration_sec(self) -> float:
        return sum(s.duration_sec for s in self.segments)


@dataclass
class BgmTrack:
    id: str
    path: Path
    mood: str = "energetic"
    tags: list[str] = field(default_factory=list)
    bpm: int | None = None
    commercial_use: bool = True
    notes: str = ""
    duration_sec: float = 0.0


@dataclass
class SegmentMatch:
    role: str
    text: str
    duration_sec: float
    visual_tags: list[str]
    asset_path: str
    asset_kind: str
    shot_type: str
    start_sec: float = 0.0
    score: float = 0.0
    reason: str = ""
    keyword_score: float = 0.0
    match_quality: str = "type"  # strong | type | weak


@dataclass
class MatchPlan:
    script_id: str
    product_id: str
    product_name: str
    product_name_zh: str
    mood: str
    width: int
    height: int
    fps: int
    total_duration_sec: float
    bgm_id: str
    bgm_path: str
    bgm_mood: str
    segments: list[SegmentMatch] = field(default_factory=list)
    output_name: str = ""
    notes: list[str] = field(default_factory=list)


def normalize_tags(values: Iterable[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        tag = str(raw).strip().lower().replace(" ", "")
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
    return out
