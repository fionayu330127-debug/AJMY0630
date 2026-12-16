"""Match product assets to script segments with tag/duration scoring and batch diversity."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import Path

from auto_cut.config import AppConfig
from auto_cut.bgm import pick_bgm
from auto_cut.models import (
    AUDIO_EXTS,
    IMAGE_EXTS,
    ROLE_SHOT_PREF,
    SHOT_TYPES,
    VIDEO_EXTS,
    BgmTrack,
    MatchPlan,
    MediaAsset,
    Product,
    Script,
    SegmentMatch,
    normalize_tags,
)
from auto_cut.term_align import find_alignment
from auto_cut.validation import ValidationError


# Keyword match must beat a full shot-type hit (5.0) plus tag/duration extras.
KEYWORD_BASE_SCORE = 10.0
KEYWORD_LEN_SCORE = 2.0
# Translation is just under an exact hit of the same length; fuzzy stays > type-match.
TRANSLATION_SCORE_DELTA = 0.5
FUZZY_BASE_SCORE = 9.0
FUZZY_LEN_SCORE = 1.5
_MIN_KEYWORD_LEN = 2
_MIN_PARTIAL_LEN = 3

_SPLIT_RE = re.compile(r"[-_.\s,，、。．！!？?；;：:…·—~～+＋/\\|()`'\"“”‘’「」『』（）()\[\]【】]+")
_PUNCT_RE = re.compile(r"[。．！!？?，,、；;：:…·—\-~～\"'“”‘’「」『』（）()\[\]【】]")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")

# Known shot / role labels are for type matching, not copy keywords.
_SHOT_LABELS = set(SHOT_TYPES) | {
    "开箱",
    "展示",
    "场景",
    "人物",
    "测评",
    "特写",
    "钩子",
    "结尾",
    "产品",
    "使用",
    "benefit",
}
_GENERIC_DIRS = {
    "clips",
    "images",
    "video",
    "videos",
    "music",
    "library",
    "products",
    "data",
    "output",
    "assets",
    "media",
}
_MEDIA_EXTS = {e.lstrip(".").lower() for e in VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS}

# Very common function words; keep the list short, no NLP tokenizer.
_STOPWORDS = {
    "你", "您", "我", "他", "她", "它", "的", "了", "是", "在", "和", "与", "或",
    "也", "就", "都", "很", "还", "这", "那", "个", "吗", "吧", "啊", "呢",
    "把", "被", "让", "给", "对", "从", "到", "为", "以", "及", "等", "着",
    "过", "如果", "因为", "所以", "而且", "但是", "然后",
    "です", "ます", "でした", "ました", "である", "ですよ", "ますよ",
    "これ", "それ", "あれ", "この", "その", "あの", "もの", "こと",
    "ため", "よう", "から", "まで", "より", "など", "として", "という",
    "して", "した", "する", "なり", "なら", "いる", "ある",
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "it",
}


class DiversityState:
    """Track clip / BGM usage across a batch so finished videos don't share sequences."""

    def __init__(self) -> None:
        self.clip_uses: Counter[str] = Counter()
        self.role_clip_uses: Counter[tuple[str, str]] = Counter()  # (role, path)
        self.bgm_uses: list[str] = []
        self.sequences: list[tuple[str, ...]] = []  # previous videos' path sequences
        self.used_in_current: set[str] = set()

    def begin_video(self) -> None:
        self.used_in_current = set()

    def record_clip(self, path: str, role: str) -> None:
        self.clip_uses[path] += 1
        self.role_clip_uses[(role, path)] += 1
        self.used_in_current.add(path)

    def record_video(self, paths: list[str], bgm_id: str) -> None:
        self.sequences.append(tuple(paths))
        self.bgm_uses.append(bgm_id)


def _norm_key(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.casefold()
    text = re.sub(r"\s+", "", text)
    return text


def _strip_known_ext(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    suffix = Path(raw).suffix.lower()
    if suffix in VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS:
        return Path(raw).stem
    return raw


def _is_valid_keyword(token: str) -> bool:
    if len(token) < _MIN_KEYWORD_LEN:
        return False
    if token.isdigit() or re.fullmatch(r"\d+", token):
        return False
    if token in _STOPWORDS or token in _SHOT_LABELS:
        return False
    if token in _MEDIA_EXTS:
        return False
    # Underscore/punctuation placeholders left by old Chinese-filename mangling.
    if re.fullmatch(r"[\W_]+", token, flags=re.UNICODE):
        return False
    if token.replace("_", "").replace("-", "").strip() == "":
        return False
    alnum = re.sub(r"[\W_]+", "", token, flags=re.UNICODE)
    if not alnum or alnum.isdigit():
        return False
    return True


def _folder_names(path: Path) -> set[str]:
    names = set(_GENERIC_DIRS)
    for parent in Path(path).parents:
        name = _norm_key(parent.name)
        if name:
            names.add(name)
    return names


def asset_keyword_tokens(asset: MediaAsset) -> list[str]:
    """Content words from the asset's own tags, display name, and filename stem.

    Product folder names are never used as keywords, even if they were copied
    into tags (the workbench adds the folder as a tag for organization).
    """
    folder_names = _folder_names(asset.path)
    sources: list[tuple[str, bool]] = []  # (raw, exclude_folder_names)
    if (asset.name or "").strip():
        sources.append((_strip_known_ext(asset.name), False))
    sources.append((_strip_known_ext(asset.path.name), False))
    for tag in asset.tags or []:
        sources.append((str(tag), True))

    tokens: list[str] = []
    seen: set[str] = set()
    for raw, exclude_folder in sources:
        raw = _strip_known_ext(raw).strip()
        if not raw:
            continue
        parts = [p for p in _SPLIT_RE.split(raw) if p]
        candidates = list(parts)
        # Keep the unsplitted label too (e.g. "腰酸背痛" or "hook_腰酸背痛").
        if raw not in candidates:
            candidates.append(raw)
        for part in candidates:
            token = _norm_key(_strip_known_ext(part))
            if not token or token in seen:
                continue
            if not _is_valid_keyword(token):
                continue
            if exclude_folder and token in folder_names:
                continue
            seen.add(token)
            tokens.append(token)
    return tokens


def _longest_substring_in(token: str, haystack: str) -> str:
    if not token or not haystack:
        return ""
    n = len(token)
    for length in range(n, 1, -1):
        for i in range(0, n - length + 1):
            sub = token[i : i + length]
            if sub in _STOPWORDS:
                continue
            if sub in haystack:
                return sub
    return ""


def _accept_partial(sub: str, token: str) -> bool:
    if len(sub) < _MIN_KEYWORD_LEN or not _is_valid_keyword(sub):
        return False
    # Exact tokens already handled elsewhere; require a substantial piece
    # of a longer CJK label so 2-char fragments like 「感到」 don't fire.
    if len(sub) >= _MIN_PARTIAL_LEN:
        return True
    return len(sub) * 2 >= len(token)


def _exact_keyword_score(length: int) -> float:
    return KEYWORD_BASE_SCORE + KEYWORD_LEN_SCORE * (max(length, _MIN_KEYWORD_LEN) - _MIN_KEYWORD_LEN)


def _translation_keyword_score(token: str, matched: str) -> float:
    n = max(len(token), len(matched), _MIN_KEYWORD_LEN)
    return max(_exact_keyword_score(n) - TRANSLATION_SCORE_DELTA, KEYWORD_BASE_SCORE)


def _fuzzy_keyword_score(token: str, matched: str) -> float:
    n = max(min(len(token), len(matched)), _MIN_KEYWORD_LEN)
    return FUZZY_BASE_SCORE + FUZZY_LEN_SCORE * (n - _MIN_KEYWORD_LEN)


def keyword_match_score(asset: MediaAsset, segment_text: str) -> tuple[float, str]:
    """Score how well this asset's labels appear in this segment's copy.

    Exact / same-script substrings stay strongest. A bilingual translation hit
    is close to exact; a looser near-meaning hit is a bit lower but still
    well above a pure shot-type score.
    """
    haystack = _PUNCT_RE.sub("", _norm_key(segment_text))
    if not haystack and not (segment_text or "").strip():
        return 0.0, ""

    best_score = 0.0
    best_reason = ""

    def consider(score: float, reason: str) -> None:
        nonlocal best_score, best_reason
        if score > best_score:
            best_score = score
            best_reason = reason

    for token in asset_keyword_tokens(asset):
        if haystack and token in haystack:
            consider(_exact_keyword_score(len(token)), f"kw={token}")
            continue
        if haystack and _CJK_RE.search(token):
            sub = _longest_substring_in(token, haystack)
            if sub and _accept_partial(sub, token):
                consider(_exact_keyword_score(len(sub)), f"kw={sub}")
        hit = find_alignment(token, segment_text)
        if hit is None:
            continue
        if hit.kind == "tr":
            consider(_translation_keyword_score(token, hit.matched), f"tr={token}→{hit.matched}")
        else:
            consider(_fuzzy_keyword_score(token, hit.matched), f"fuzzy={token}≈{hit.matched}")

    return best_score, best_reason


def match_quality_for(asset: MediaAsset, segment_text: str, kw_score: float) -> str:
    """Classify content match strength for the shot-plan UI.

    strong = name/tag keyword (or translation) hit the spoken line
    type   = only shot-type / role preference matched
    weak   = no content words left on the asset (e.g. underscore names)
    """
    tokens = asset_keyword_tokens(asset)
    if not tokens:
        return "weak"
    if kw_score >= KEYWORD_BASE_SCORE:
        return "strong"
    # Display/file name is only placeholders -> still weak even if a type tag remains.
    name_blob = f"{asset.name or ''} {Path(asset.path).stem}"
    if re.fullmatch(r"[\W_\d\s]*", name_blob or "", flags=re.UNICODE):
        return "weak"
    return "type"


def _opening_shot_bonus(asset: MediaAsset, role: str, segment_index: int) -> tuple[float, str]:
    """Prefer hook / product-on-camera for the first ~3 seconds (opening segment)."""
    if segment_index != 0 and role != "hook":
        return 0.0, ""
    if role != "hook" and segment_index != 0:
        return 0.0, ""
    # Opening segment: hook label or product showcase beats a generic lifestyle roll.
    if asset.shot_type in ("hook", "product", "closeup"):
        return 3.0, f"open={asset.shot_type}"
    if asset.shot_type in ("unbox", "feature"):
        return 1.5, f"open-alt={asset.shot_type}"
    return 0.0, ""


def _score_asset(
    asset: MediaAsset,
    role: str,
    visual_tags: list[str],
    target_dur: float,
    cfg: AppConfig,
    state: DiversityState,
    segment_text: str = "",
    segment_index: int = 0,
) -> tuple[float, str]:
    reasons: list[str] = []
    score = 0.0
    wanted = normalize_tags(list(visual_tags) + [role])
    prefs = ROLE_SHOT_PREF.get(role, ("product",))

    if cfg.prefer_shot_type:
        if asset.shot_type == role:
            score += 5.0
            reasons.append(f"shot=role:{asset.shot_type}")
        elif asset.shot_type in wanted:
            score += 3.5
            reasons.append(f"shot=tag:{asset.shot_type}")
        elif asset.shot_type in prefs:
            # earlier in the preference list is better
            idx = prefs.index(asset.shot_type)
            score += max(2.5 - 0.4 * idx, 0.8)
            reasons.append(f"pref[{idx}]={asset.shot_type}")
        else:
            score += 0.2

    overlap = len(set(normalize_tags(asset.tags)) & set(wanted))
    if overlap:
        score += 1.4 * overlap
        reasons.append(f"tags+{overlap}")

    # Duration: videos long enough to cover the segment are preferred (we can trim)
    if asset.kind == "video":
        dur = asset.duration_sec
        if dur >= max(target_dur, cfg.min_clip_duration_sec):
            delta = abs(dur - target_dur)
            score += 1.2 if delta <= cfg.duration_tolerance_sec else 0.7
            reasons.append("dur-ok")
        elif dur >= cfg.min_clip_duration_sec:
            score += 0.35  # will loop
            reasons.append("dur-loop")
        else:
            score -= 0.2
    else:
        score += 0.15  # stills work, but rank below video when both exist
        reasons.append("image")

    path = str(asset.path)
    if path in state.used_in_current:
        score -= cfg.diversity_penalty * 3.0
        reasons.append("same-video")
    score -= cfg.diversity_penalty * state.clip_uses[path]
    if state.clip_uses[path]:
        reasons.append(f"batch-used={state.clip_uses[path]}")
    # Extra penalty if the same clip was already used for this role in the batch
    role_used = state.role_clip_uses[(role, path)]
    if role_used:
        score -= cfg.diversity_penalty * 0.8 * role_used
        reasons.append("same-role")

    kw_score, kw_reason = keyword_match_score(asset, segment_text)
    if kw_score:
        score += kw_score
        reasons.append(kw_reason)

    open_bonus, open_reason = _opening_shot_bonus(asset, role, segment_index)
    if open_bonus:
        score += open_bonus
        reasons.append(open_reason)

    # Soft penalty when the asset has no content words left (underscore-only names).
    if not asset_keyword_tokens(asset):
        score -= 1.5
        reasons.append("no-content-kw")

    return score, ",".join(reasons) or "fallback"


def pick_asset(
    assets: list[MediaAsset],
    role: str,
    visual_tags: list[str],
    target_dur: float,
    cfg: AppConfig,
    state: DiversityState,
    segment_text: str = "",
    segment_index: int = 0,
) -> tuple[MediaAsset, float, str]:
    videos = [a for a in assets if a.kind == "video"]
    images = [a for a in assets if a.kind == "image"]
    pool = videos if videos else images
    if not pool and cfg.allow_images_if_needed:
        pool = images
    if not pool:
        raise ValidationError("没有可匹配的素材（视频与图片均为空）。")

    ranked = []
    for asset in pool:
        score, reason = _score_asset(
            asset,
            role,
            visual_tags,
            target_dur,
            cfg,
            state,
            segment_text=segment_text,
            segment_index=segment_index,
        )
        ranked.append((score, asset, reason))
    ranked.sort(key=lambda x: (-x[0], x[1].path.name))
    score, asset, reason = ranked[0]

    # If the top pick is already used in this video and an unused alternative exists, take it
    unused = [r for r in ranked if str(r[1].path) not in state.used_in_current]
    if unused and str(asset.path) in state.used_in_current:
        score, asset, reason = unused[0]
        reason += ",avoid-repeat"
    return asset, score, reason


def _start_offset(
    asset: MediaAsset,
    target_dur: float,
    variant_salt: int,
    role: str = "",
    segment_index: int = 0,
) -> float:
    if asset.kind != "video":
        return 0.0
    if asset.duration_sec <= target_dur + 0.05:
        return 0.0
    slack = asset.duration_sec - target_dur
    # Opening / hook: keep near the head of the clip (no vision labels available).
    if segment_index == 0 or role == "hook":
        step = slack / 5.0 if slack > 0 else 0.0
        return round(min(max(0.0, (variant_salt % 2) * step), slack), 3)
    step = slack / 3.0 if slack > 0 else 0.0
    return round(min(max(0.0, (variant_salt % 3) * step), slack), 3)


def _resolve_forced_asset(
    assets: list[MediaAsset],
    forced: dict | None,
    path_to_asset: dict[str, MediaAsset] | None = None,
    id_to_asset: dict[str, MediaAsset] | None = None,
) -> MediaAsset | None:
    if not forced or not isinstance(forced, dict):
        return None
    path_to_asset = path_to_asset or {}
    id_to_asset = id_to_asset or {}
    vid = str(forced.get("videoId") or forced.get("video_id") or forced.get("id") or "").strip()
    if vid and vid in id_to_asset:
        return id_to_asset[vid]
    raw_path = str(forced.get("asset_path") or forced.get("path") or "").strip()
    if raw_path:
        key = str(Path(raw_path).expanduser().resolve()) if Path(raw_path).exists() else raw_path
        if key in path_to_asset:
            return path_to_asset[key]
        for asset in assets:
            if str(asset.path) == raw_path or asset.path.name == Path(raw_path).name:
                return asset
    return None


def _build_segment_match(
    seg,
    asset: MediaAsset,
    score: float,
    reason: str,
    start: float,
) -> SegmentMatch:
    kw_score, _kw_reason = keyword_match_score(asset, seg.text)
    quality = match_quality_for(asset, seg.text, kw_score)
    return SegmentMatch(
        role=seg.role,
        text=seg.text,
        duration_sec=seg.duration_sec,
        visual_tags=list(seg.visual_tags),
        asset_path=str(asset.path),
        asset_kind=asset.kind,
        shot_type=asset.shot_type,
        start_sec=start,
        score=round(score, 3),
        reason=reason,
        keyword_score=round(float(kw_score or 0.0), 3),
        match_quality=quality,
    )


def plan_script(
    cfg: AppConfig,
    product: Product,
    script: Script,
    assets: list[MediaAsset],
    tracks: list[BgmTrack],
    state: DiversityState | None = None,
    variant_salt: int = 0,
    forced_segments: list | None = None,
    id_to_asset: dict[str, MediaAsset] | None = None,
) -> MatchPlan:
    if state is None:
        state = DiversityState()
    state.begin_video()

    if not assets:
        raise ValidationError(
            f"产品「{product.id}」（{product.name_zh}）没有可用素材。"
            f"请把视频放到 {product.folder}/clips/，或把图片放到 {product.folder}/images/。"
        )

    width = cfg.width
    height = cfg.height
    path_to_asset = {str(a.path.resolve()): a for a in assets}
    id_to_asset = id_to_asset or {}
    forced_list = list(forced_segments or [])

    def match_one(i: int, seg, salt: int) -> SegmentMatch:
        forced = forced_list[i] if i < len(forced_list) else None
        forced_asset = _resolve_forced_asset(assets, forced, path_to_asset, id_to_asset)
        if forced_asset is not None:
            asset = forced_asset
            score, reason = _score_asset(
                asset,
                seg.role,
                seg.visual_tags,
                seg.duration_sec,
                cfg,
                state,
                segment_text=seg.text,
                segment_index=i,
            )
            reason = (reason + ",forced") if reason else "forced"
            start = float((forced or {}).get("start_sec") or (forced or {}).get("startSec") or 0.0)
            if "start_sec" not in (forced or {}) and "startSec" not in (forced or {}):
                start = _start_offset(asset, seg.duration_sec, salt, role=seg.role, segment_index=i)
        else:
            asset, score, reason = pick_asset(
                assets,
                seg.role,
                seg.visual_tags,
                seg.duration_sec,
                cfg,
                state,
                segment_text=seg.text,
                segment_index=i,
            )
            start = _start_offset(asset, seg.duration_sec, salt, role=seg.role, segment_index=i)
        return _build_segment_match(seg, asset, score, reason, start)

    segs: list[SegmentMatch] = []
    for i, seg in enumerate(script.segments):
        match = match_one(i, seg, variant_salt + i)
        segs.append(match)
        state.record_clip(str(Path(match.asset_path)), seg.role)

    bgm, bgm_score, bgm_reason = pick_bgm(
        cfg, tracks, script, product.tags, used_ids=state.bgm_uses
    )
    sequence = [m.asset_path for m in segs]
    # Reshuffle only when nothing was forced by the user.
    if tuple(sequence) in state.sequences and not any(forced_list):
        state.begin_video()
        segs = []
        for i, seg in enumerate(script.segments):
            match = match_one(i, seg, variant_salt + i + 7)
            match.reason = (match.reason + ",reshuffle") if match.reason else "reshuffle"
            segs.append(match)
            state.record_clip(str(Path(match.asset_path)), seg.role)
        sequence = [m.asset_path for m in segs]

    total = sum(s.duration_sec for s in segs)
    output_name = f"{script.id}.mp4"
    plan = MatchPlan(
        script_id=script.id,
        product_id=product.id,
        product_name=product.name,
        product_name_zh=product.name_zh,
        mood=script.mood,
        width=width,
        height=height,
        fps=cfg.fps,
        total_duration_sec=round(total, 3),
        bgm_id=bgm.id,
        bgm_path=str(bgm.path),
        bgm_mood=bgm.mood,
        segments=segs,
        output_name=output_name,
        notes=[f"bgm score={bgm_score:.2f} ({bgm_reason})"],
    )
    state.record_video(sequence, bgm.id)
    return plan


def format_plan_text(plan: MatchPlan) -> str:
    lines = [
        f"计划 {plan.script_id}  |  {plan.product_name_zh} / {plan.product_name}",
        f"  时长 {plan.total_duration_sec:.2f}s  {plan.width}x{plan.height}@{plan.fps}fps  氛围 {plan.mood}",
        f"  BGM  {plan.bgm_id}  ({plan.bgm_mood})  {plan.bgm_path}",
    ]
    t = 0.0
    for i, seg in enumerate(plan.segments, 1):
        name = Path(seg.asset_path).name
        lines.append(
            f"  {i}. [{t:5.2f}–{t + seg.duration_sec:5.2f}] {seg.role:8s}  "
            f"{seg.asset_kind}/{seg.shot_type}  {name}  @ {seg.start_sec:.2f}s  "
            f"score={seg.score}  {seg.text}"
        )
        t += seg.duration_sec
    for note in plan.notes:
        lines.append(f"  注：{note}")
    return "\n".join(lines)
