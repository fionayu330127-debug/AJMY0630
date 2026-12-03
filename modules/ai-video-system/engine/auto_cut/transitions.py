"""Per-junction transition decisions: hard cut vs short fade.

The workbench does not expose a transition picker. Default mode is ``auto``:

- Same role (several cuts inside one section) → hard cut
- Same shot type (visually similar consecutive clips) → hard cut
- Role **and** shot type both changed (e.g. hook→demo, closeup→lifestyle,
  demo→cta) → short fade (``fade_sec``, default 0.12s)
- If either side is too short (duration ≤ 2× fade) → hard cut, so the
  transition cannot eat the shot
- Forced ``cut`` / ``fade`` remain available in config for tests; unknown
  values fall back to ``auto``
"""

from __future__ import annotations

from typing import Any, Sequence

TRANSITION_MODES = ("auto", "cut", "fade")
DEFAULT_TRANSITION_TYPE = "auto"
DEFAULT_FADE_SEC = 0.12
# Keep fades short; matches the previous renderer clamp.
MAX_FADE_SEC = 0.4
MIN_FADE_SEC = 0.04


def normalize_transition_type(value: str | None) -> str:
    mode = str(value or DEFAULT_TRANSITION_TYPE).strip().lower()
    if mode not in TRANSITION_MODES:
        return DEFAULT_TRANSITION_TYPE
    return mode


def clamp_fade_sec(fade_sec: float | None) -> float:
    fade = float(fade_sec if fade_sec is not None else DEFAULT_FADE_SEC)
    if fade <= 0:
        return 0.0
    return min(fade, min(MAX_FADE_SEC, max(MIN_FADE_SEC, fade)))


def normalize_label(value: Any) -> str:
    return str(value or "").strip().lower()


def decide_junction_transition(
    *,
    prev_role: str = "",
    prev_shot_type: str = "",
    prev_duration_sec: float = 0.0,
    next_role: str = "",
    next_shot_type: str = "",
    next_duration_sec: float = 0.0,
    fade_sec: float = DEFAULT_FADE_SEC,
    transition_type: str = DEFAULT_TRANSITION_TYPE,
) -> str:
    """Return ``cut`` or ``fade`` for the junction between two segments."""
    mode = normalize_transition_type(transition_type)
    fade = clamp_fade_sec(fade_sec)
    if mode == "cut" or fade <= 0:
        return "cut"
    min_needed = 2.0 * fade
    if float(prev_duration_sec or 0) <= min_needed or float(next_duration_sec or 0) <= min_needed:
        return "cut"
    if mode == "fade":
        return "fade"
    # auto: 同类镜头连续（同一角色，或相同 shot type）→ 硬切
    # 镜头类型与角色都变了 → 短淡入淡出
    if normalize_label(prev_role) == normalize_label(next_role):
        return "cut"
    if normalize_label(prev_shot_type) == normalize_label(next_shot_type):
        return "cut"
    return "fade"


def _seg_field(seg: Any, *names: str, default: Any = "") -> Any:
    for name in names:
        if isinstance(seg, dict) and name in seg:
            return seg[name]
        if hasattr(seg, name):
            return getattr(seg, name)
    return default


def plan_segment_transitions(
    segments: Sequence[Any],
    fade_sec: float = DEFAULT_FADE_SEC,
    transition_type: str = DEFAULT_TRANSITION_TYPE,
) -> list[str]:
    """Decision for each junction ``segments[i] → segments[i+1]``."""
    decisions: list[str] = []
    for i in range(len(segments) - 1):
        a, b = segments[i], segments[i + 1]
        decisions.append(
            decide_junction_transition(
                prev_role=str(_seg_field(a, "role") or ""),
                prev_shot_type=str(_seg_field(a, "shot_type", "shotType") or ""),
                prev_duration_sec=float(_seg_field(a, "duration_sec", "duration", default=0) or 0),
                next_role=str(_seg_field(b, "role") or ""),
                next_shot_type=str(_seg_field(b, "shot_type", "shotType") or ""),
                next_duration_sec=float(_seg_field(b, "duration_sec", "duration", default=0) or 0),
                fade_sec=fade_sec,
                transition_type=transition_type,
            )
        )
    return decisions


def group_parts_by_transitions(parts: Sequence[Any], decisions: Sequence[str]) -> list[list[Any]]:
    """Split ``parts`` into runs joined by hard cuts; fades start a new group."""
    if not parts:
        return []
    if len(decisions) != len(parts) - 1:
        raise ValueError("decisions must have len(parts) - 1 entries")
    groups: list[list[Any]] = [[parts[0]]]
    for i, decision in enumerate(decisions):
        if decision == "fade":
            groups.append([parts[i + 1]])
        else:
            groups[-1].append(parts[i + 1])
    return groups
