"""Load the commercial BGM catalog and pick a track by mood/tags with batch diversity."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import yaml

from auto_cut.config import AppConfig
from auto_cut.media import probe_media
from auto_cut.models import AUDIO_EXTS, BgmTrack, Script, normalize_tags
from auto_cut.validation import ValidationError

# Close-enough mood neighbours used when an exact mood is missing
MOOD_NEIGHBORS = {
    "energetic": ["upbeat", "determined", "cheerful"],
    "upbeat": ["energetic", "cheerful", "playful"],
    "cheerful": ["upbeat", "playful", "fresh"],
    "playful": ["cheerful", "upbeat", "fresh"],
    "fresh": ["cheerful", "warm", "playful"],
    "warm": ["calm", "fresh", "cheerful"],
    "calm": ["warm", "fresh"],
    "determined": ["energetic", "upbeat"],
}


def load_catalog(cfg: AppConfig, probe: bool = True) -> list[BgmTrack]:
    tracks: list[BgmTrack] = []
    catalog_path = cfg.bgm_catalog
    entries: list[dict] = []
    if catalog_path.is_file():
        data = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
        if isinstance(data, list):
            entries = data
        elif isinstance(data, dict):
            entries = list(data.get("tracks") or data.get("items") or [])
    seen: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rel = entry.get("file") or entry.get("path")
        if not rel:
            continue
        path = Path(rel)
        if not path.is_absolute():
            path = cfg.bgm_dir / path
        if not path.is_file():
            continue
        tid = str(entry.get("id") or path.stem)
        bpm = entry.get("bpm")
        track = BgmTrack(
            id=tid,
            path=path.resolve(),
            mood=str(entry.get("mood") or "energetic").lower(),
            tags=normalize_tags(entry.get("tags") or []),
            bpm=int(bpm) if bpm not in (None, "") else None,
            commercial_use=bool(entry.get("commercial_use", True)),
            notes=str(entry.get("notes") or ""),
        )
        tracks.append(track)
        seen.add(track.path)

    # Also pick up loose audio files not yet in the catalog
    if cfg.bgm_dir.is_dir():
        for path in sorted(cfg.bgm_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in AUDIO_EXTS:
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            tracks.append(
                BgmTrack(
                    id=path.stem,
                    path=resolved,
                    mood="energetic",
                    tags=normalize_tags([path.stem]),
                    commercial_use=True,
                    notes="未写入 catalog.yaml，按文件名自动收录",
                )
            )

    if probe:
        for track in tracks:
            try:
                duration, _, _ = probe_media(track.path)
                track.duration_sec = duration
            except Exception:
                track.duration_sec = 0.0
    return tracks


def eligible_tracks(cfg: AppConfig, tracks: list[BgmTrack]) -> list[BgmTrack]:
    if not cfg.require_commercial_use:
        return list(tracks)
    allowed = [t for t in tracks if t.commercial_use]
    return allowed


def score_track(track: BgmTrack, script: Script, product_tags: list[str]) -> float:
    score = 0.0
    mood = (script.mood or "").lower()
    if track.mood == mood:
        score += 4.0
    elif track.mood in MOOD_NEIGHBORS.get(mood, []):
        score += 2.0
    wanted = set(normalize_tags(list(script.tags) + list(product_tags) + [mood]))
    have = set(normalize_tags(track.tags + [track.mood]))
    score += 1.2 * len(wanted & have)
    return score


def pick_bgm(
    cfg: AppConfig,
    tracks: list[BgmTrack],
    script: Script,
    product_tags: list[str],
    used_ids: list[str] | None = None,
) -> tuple[BgmTrack, float, str]:
    pool = eligible_tracks(cfg, tracks)
    if not pool:
        # If the commercial_use filter emptied the library, say so clearly
        if tracks and cfg.require_commercial_use:
            raise ValidationError(
                "BGM 库里没有标记 commercial_use: true 的曲子。"
                "请在 catalog.yaml 中确认授权标记，或在配置里将 bgm.require_commercial_use 设为 false。"
            )
        raise ValidationError(
            f"商业 BGM 库为空。请在 {cfg.bgm_dir} 放入音频并更新 {cfg.bgm_catalog}。"
        )
    used = Counter(used_ids or [])
    ranked: list[tuple[float, BgmTrack, str]] = []
    for track in pool:
        base = score_track(track, script, product_tags)
        penalty = cfg.diversity_penalty * 1.6 * used[track.id]
        unused_bonus = 1.8 if used[track.id] == 0 else 0.0
        final = base - penalty + unused_bonus
        reason = f"mood={track.mood} base={base:.1f} used={used[track.id]}"
        ranked.append((final, track, reason))
    ranked.sort(key=lambda x: (-x[0], x[1].id))
    best_score, best, reason = ranked[0]
    return best, best_score, reason
