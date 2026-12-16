#!/usr/bin/env python3
"""ERP mix-job CLI: read a job JSON, plan+render finished MP4s, write a manifest.

Invocation (any of these work; engine/ must be importable, or this file
bootstraps sys.path itself):

    python erp_mix.py --job /path/to/job.json
    python -m erp_mix --job /path/to/job.json          # cwd = engine/
    python -m engine.erp_mix --job /path/to/job.json   # cwd = modules/ai-video-system/

Exit codes: 0 completed, 2 validation/input error, 1 render/runtime error.
On failure a manifest with status=failed and a clear error is still written
when an output/work directory is known. Narration failures raise instead of
emitting a silent “narrated” file.
"""

from __future__ import annotations

import argparse
import re
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))
os.environ.setdefault("AUTO_CUT_ROOT", str(ENGINE_DIR))

from auto_cut.config import AppConfig, load_config  # noqa: E402
from auto_cut.fission import copy_to_script, infer_mood, infer_theme  # noqa: E402
from auto_cut.matcher import DiversityState, plan_script  # noqa: E402
from auto_cut.media import IMAGE_EXTS, VIDEO_EXTS, parse_filename_tags, probe_media  # noqa: E402
from auto_cut.models import BgmTrack, MediaAsset, Product, normalize_tags  # noqa: E402
from auto_cut.narration import VOICE_LABELS, normalize_narration, preflight_narration  # noqa: E402
from auto_cut.renderer import render_plan  # noqa: E402
from auto_cut.validation import ValidationError, require_ffmpeg, require_font  # noqa: E402

# Chinese / Japanese type labels used only as shot types, not content keywords.
_TAG_TO_SHOT = {
    "开箱": "unbox",
    "展示": "demo",
    "场景": "lifestyle",
    "人物": "lifestyle",
    "测评": "feature",
    "特写": "closeup",
    "钩子": "hook",
    "结尾": "cta",
    "产品": "product",
    "开場": "hook",
    "フック": "hook",
    "クローズアップ": "closeup",
    "開封": "unbox",
    "デモ": "demo",
    "使用": "demo",
    "CTA": "cta",
    "cta": "cta",
    "hook": "hook",
    "closeup": "closeup",
    "unbox": "unbox",
    "demo": "demo",
    "lifestyle": "lifestyle",
    "feature": "feature",
    "product": "product",
    "pack": "pack",
    "beforeafter": "beforeafter",
}

_MIN_DURATION = 3.0
_MAX_DURATION = 300.0


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _as_str_list(value: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(value, str):
        raw_items = [value]
    else:
        raw_items = _as_list(value)
    for item in raw_items:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _job_tags(item: dict) -> list[str]:
    """Collect tag-like fields. Folder names are intentionally ignored."""
    tags: list[str] = []
    for key in ("tags", "tag", "label", "labels"):
        if key not in item:
            continue
        tags.extend(_as_str_list(item.get(key)))
    return tags


def _display_name(item: dict, path: Path) -> str:
    for key in ("name", "display_name", "file_name", "fileName", "filename"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return path.name


def _file_name(item: dict, path: Path) -> str:
    for key in ("file_name", "fileName", "filename", "original_name"):
        value = str(item.get(key) or "").strip()
        if value:
            return Path(value).name
    # Fall back to display name only when it looks like a file, else the real stem.
    name = str(item.get("name") or "").strip()
    if name and Path(name).suffix.lower() in VIDEO_EXTS | IMAGE_EXTS:
        return Path(name).name
    return path.name


def _shot_from_item(item: dict, display_name: str, file_name: str) -> str:
    for raw in _job_tags(item):
        key = raw.strip()
        if key in _TAG_TO_SHOT:
            return _TAG_TO_SHOT[key]
        lowered = key.lower()
        if lowered in _TAG_TO_SHOT:
            return _TAG_TO_SHOT[lowered]
    for label in (file_name, display_name):
        shot, _ = parse_filename_tags(label)
        if shot and shot != "product":
            return shot
    return "product"


def _kind_of(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTS:
        return "image"
    return "video"


def videos_from_job(items: list[dict]) -> list[tuple[MediaAsset, dict]]:
    if len(items) < 2:
        raise ValidationError("请至少选择 2 段视频素材。")
    assets: list[tuple[MediaAsset, dict]] = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValidationError(f"视频素材第 {index + 1} 项格式无效。")
        path = Path(str(raw.get("path") or raw.get("file") or "")).expanduser()
        if not path.is_file():
            label = raw.get("name") or raw.get("id") or path
            raise ValidationError(f"视频文件不存在：{label}")
        path = path.resolve()
        display = _display_name(raw, path)
        file_name = _file_name(raw, path)
        shot = _shot_from_item(raw, display, file_name)
        # Content tags + type tag + original file name. Never the folder name.
        tag_values = [shot, *_job_tags(raw), Path(file_name).stem, Path(display).stem]
        duration = float(raw.get("duration_sec") or raw.get("duration") or 0) or 0.0
        width = int(raw.get("width") or 0)
        height = int(raw.get("height") or 0)
        if duration <= 0 or width <= 0 or height <= 0:
            try:
                probed_dur, probed_w, probed_h = probe_media(path)
            except Exception as exc:  # noqa: BLE001
                raise ValidationError(f"无法读取视频信息：{display}（{exc}）") from exc
            duration = duration or probed_dur
            width = width or probed_w
            height = height or probed_h
        asset = MediaAsset(
            path=path,
            kind=_kind_of(path),
            shot_type=shot,
            tags=normalize_tags(tag_values),
            duration_sec=duration,
            width=width,
            height=height,
            source="erp",
            name=display,
        )
        meta = {
            "id": str(raw.get("id") or ""),
            "name": display,
            "tag": next((t for t in _job_tags(raw) if t in _TAG_TO_SHOT), shot),
            "file_name": file_name,
        }
        assets.append((asset, meta))
    return assets


def _mood_en(raw: str) -> str:
    mapping = {
        "欢快": "cheerful",
        "舒缓": "calm",
        "燃": "energetic",
        "温馨": "warm",
        "轻松": "playful",
        "清新": "fresh",
        "活力": "energetic",
    }
    text = (raw or "").strip()
    return mapping.get(text, text or "energetic")


def music_from_job(job: dict) -> list[BgmTrack]:
    tracks: list[BgmTrack] = []
    items = _as_list(job.get("music") or job.get("tracks"))
    single = job.get("music_path") or job.get("musicPath")
    if single and not items:
        items = [{"path": single}]
    seen: set[Path] = set()
    for index, raw in enumerate(items):
        if isinstance(raw, str):
            raw = {"path": raw}
        if not isinstance(raw, dict):
            continue
        path = Path(str(raw.get("path") or raw.get("file") or "")).expanduser()
        if not path.is_file():
            label = raw.get("name") or raw.get("id") or path
            raise ValidationError(f"背景音乐文件不存在：{label}")
        path = path.resolve()
        if path in seen:
            continue
        seen.add(path)
        mood_zh = str(raw.get("mood") or raw.get("tag") or "")
        name = str(raw.get("name") or path.stem)
        tracks.append(
            BgmTrack(
                id=str(raw.get("id") or path.stem or f"bgm-{index + 1}"),
                path=path,
                mood=_mood_en(mood_zh),
                tags=normalize_tags([mood_zh, _mood_en(mood_zh), name]),
                commercial_use=True,
                notes=name,
                duration_sec=float(raw.get("duration_sec") or raw.get("duration") or 0) or 0.0,
            )
        )
    if not tracks:
        raise ValidationError("请选择背景音乐，或改用「AI 根据文案和风格自动匹配」。")
    return tracks


def _virtual_product(mood: str) -> Product:
    return Product(
        id="mix",
        name="混剪",
        name_zh="混剪",
        category="mix",
        selling_points=[],
        tags=[],
        mood=mood or "energetic",
        folder=Path("."),
    )



def _sanitize_theme(theme: str) -> str:
    raw = (theme or "").strip() or "混剪"
    # Windows-safe filename piece; keep CJK / alnum.
    cleaned = re.sub(r'[\/:*?"<>|]+', "_", raw)
    cleaned = re.sub(r"\s+", "", cleaned)
    return (cleaned[:24] or "混剪")


def _segment_preview(plan, path_to_meta: dict[str, dict]) -> list[dict]:
    out = []
    t = 0.0
    for seg in plan.segments:
        key = str(Path(seg.asset_path).resolve())
        meta = path_to_meta.get(key) or {}
        out.append(
            {
                "role": seg.role,
                "text": seg.text,
                "duration_sec": seg.duration_sec,
                "start_at": round(t, 3),
                "videoId": str(meta.get("id") or ""),
                "clip_name": str(meta.get("name") or Path(seg.asset_path).name),
                "clip_tag": str(meta.get("tag") or seg.shot_type),
                "shot_type": seg.shot_type,
                "asset_path": seg.asset_path,
                "start_sec": seg.start_sec,
                "score": seg.score,
                "keyword_score": getattr(seg, "keyword_score", 0.0),
                "match_quality": getattr(seg, "match_quality", "type"),
                "reason": seg.reason,
            }
        )
        t += float(seg.duration_sec or 0)
    return out


def build_plans(
    cfg: AppConfig,
    copies: list[str],
    video_items: list[dict],
    tracks: list[BgmTrack],
    duration_sec: float,
    requirements: str = "",
    themes: list[str] | None = None,
    shot_plans: list | None = None,
    copy_indices: list[int] | None = None,
) -> list[dict]:
    copies = [str(c).strip() for c in copies if str(c).strip()]
    if not copies:
        raise ValidationError("请至少保留一条文案。")
    duration_sec = float(duration_sec)
    if duration_sec < _MIN_DURATION or duration_sec > _MAX_DURATION:
        raise ValidationError(f"视频时长需在 {int(_MIN_DURATION)} 到 {int(_MAX_DURATION)} 秒之间。")

    paired = videos_from_job(video_items)
    assets = [asset for asset, _ in paired]
    path_to_meta: dict[str, dict] = {}
    id_to_asset: dict[str, MediaAsset] = {}
    for asset, meta in paired:
        path_to_meta[str(asset.path.resolve())] = meta
        vid = str(meta.get("id") or "").strip()
        if vid:
            id_to_asset[vid] = asset

    product = _virtual_product("energetic")
    state = DiversityState()
    plans_out: list[dict] = []
    track_name = {t.id: (t.notes or t.id) for t in tracks}
    theme_list = list(themes or [])
    shot_list = list(shot_plans or [])
    # copy_indices are 0-based positions into the original copies array.
    if copy_indices is None:
        selected = list(range(len(copies)))
    else:
        selected = []
        for raw in copy_indices:
            try:
                idx = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(copies) and idx not in selected:
                selected.append(idx)
        if not selected:
            raise ValidationError("样片/批量所选文案为空。")

    for out_i, i in enumerate(selected):
        copy = copies[i]
        mood = infer_mood(copy, requirements)
        product.mood = mood
        theme_raw = ""
        if i < len(theme_list) and str(theme_list[i] or "").strip():
            theme_raw = str(theme_list[i]).strip()
        elif out_i < len(shot_list) and isinstance(shot_list[out_i], dict):
            theme_raw = str(shot_list[out_i].get("theme") or "").strip()
        if not theme_raw:
            theme_raw = infer_theme(copy, requirements, fallback=f"主题{i + 1}")
        theme = _sanitize_theme(theme_raw)

        forced = None
        # Prefer shot_plans aligned to original copy index via copyIndex, else by order.
        for sp in shot_list:
            if not isinstance(sp, dict):
                continue
            if sp.get("copyIndex") is not None and int(sp.get("copyIndex")) == i:
                forced = sp.get("segments") or []
                break
        if forced is None and out_i < len(shot_list) and isinstance(shot_list[out_i], dict):
            if shot_list[out_i].get("copyIndex") is None:
                forced = shot_list[out_i].get("segments")

        script = copy_to_script(
            copy,
            script_id=f"mix-{i + 1:02d}",
            duration_sec=duration_sec,
            mood=mood,
            product_id="mix",
            title=f"{theme} {i + 1}",
        )
        plan = plan_script(
            cfg,
            product,
            script,
            assets,
            tracks,
            state=state,
            variant_salt=i * 3,
            forced_segments=forced,
            id_to_asset=id_to_asset,
        )
        plan.output_name = f"{theme}_{out_i + 1}.mp4"
        clip_ids: list[str] = []
        clip_tags: list[str] = []
        clip_names: list[str] = []
        for seg in plan.segments:
            key = str(Path(seg.asset_path).resolve())
            meta = path_to_meta.get(key) or {}
            clip_ids.append(str(meta.get("id") or ""))
            clip_tags.append(str(meta.get("tag") or seg.shot_type))
            clip_names.append(str(meta.get("name") or Path(seg.asset_path).name))
        plans_out.append(
            {
                "index": i + 1,
                "copy_index": i,
                "script_id": plan.script_id,
                "copy": copy,
                "theme": theme_raw,
                "theme_safe": theme,
                "mood": plan.mood,
                "duration_sec": plan.total_duration_sec,
                "clip_tags": clip_tags,
                "clip_ids": clip_ids,
                "clip_names": clip_names,
                "segments": _segment_preview(plan, path_to_meta),
                "bgm_id": plan.bgm_id,
                "bgm_name": track_name.get(plan.bgm_id, plan.bgm_id),
                "bgm_mood": plan.bgm_mood,
                "plan": plan,
            }
        )
    return plans_out


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _progress(work_dir: Path, payload: dict) -> None:
    _write_json(work_dir / "progress.json", payload)


def _manifest_result(item: dict, dest: Path, narration: str) -> dict:
    duration_sec = float(item.get("duration_sec") or 0)
    return {
        "id": item["script_id"],
        "name": dest.name,
        "file": dest.name,
        "path": str(dest),
        "copy": item["copy"],
        "theme": item.get("theme") or "",
        "music": item["bgm_name"],
        "narration": narration if narration != "off" else "off",
        "narration_label": VOICE_LABELS.get(narration, "不朗读") if narration != "off" else "不朗读",
        "duration": int(round(duration_sec)),
        "duration_sec": duration_sec,
        "clip_tags": item["clip_tags"],
        "clip_names": item["clip_names"],
        "videoIds": item["clip_ids"],
        "segments": item.get("segments") or [],
    }


def run_job(job: dict, cfg: AppConfig | None = None) -> dict:
    work_dir = Path(str(job.get("work_dir") or job.get("workDir") or "")).expanduser()
    output_dir = Path(str(job.get("output_dir") or job.get("outputDir") or "")).expanduser()
    if not work_dir.parts:
        raise ValidationError("job JSON 缺少 work_dir。")
    if not output_dir.parts:
        output_dir = work_dir
    work_dir = work_dir.resolve()
    output_dir = output_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    if cfg is None:
        config_path = job.get("config") or job.get("config_path")
        cfg = load_config(root=ENGINE_DIR, config_path=config_path)
    cfg.root = ENGINE_DIR
    cfg.output_dir = output_dir
    cfg.width = int(job.get("width") or cfg.width or 1080)
    cfg.height = int(job.get("height") or cfg.height or 1920)
    cfg.fps = int(job.get("fps") or cfg.fps or 30)
    # ERP music is the merchant's own library; do not require catalog flags.
    cfg.require_commercial_use = False

    duration_sec = float(job.get("duration") or job.get("duration_sec") or cfg.target_duration_sec)
    subtitle_repair = str(job.get("subtitle_repair") or job.get("subtitleRepair") or "auto").strip().lower()
    cover = subtitle_repair not in {"none", "off", "no", "false", "0"}
    narration = normalize_narration(
        job.get("narration") or job.get("narrationMode") or job.get("narration_mode"),
        job.get("narration_voice") or job.get("narrationVoice") or job.get("voice"),
    )
    requirements = str(job.get("requirements") or job.get("copyRequirements") or "")
    copies = _as_str_list(job.get("copies"))
    video_items = [v for v in _as_list(job.get("videos")) if isinstance(v, dict)]
    themes = [str(t or "") for t in _as_list(job.get("themes"))]
    shot_plans = [s for s in _as_list(job.get("shot_plans") or job.get("shotPlans")) if isinstance(s, dict)]
    copy_indices_raw = job.get("copy_indices") if job.get("copy_indices") is not None else job.get("copyIndices")
    copy_indices = None
    if copy_indices_raw is not None:
        copy_indices = []
        for raw in _as_list(copy_indices_raw):
            try:
                copy_indices.append(int(raw))
            except (TypeError, ValueError):
                continue
    plan_only = bool(job.get("plan_only") or job.get("planOnly") or job.get("preview_only"))

    require_ffmpeg()
    if not plan_only:
        require_font(cfg)
        if narration != "off":
            preflight_narration(cfg)

    tracks = music_from_job(job)
    plans = build_plans(
        cfg,
        copies,
        video_items,
        tracks,
        duration_sec,
        requirements,
        themes=themes,
        shot_plans=shot_plans,
        copy_indices=copy_indices,
    )

    preview = [
        {
            "index": item["index"],
            "copy_index": item.get("copy_index", item["index"] - 1),
            "copy": item["copy"],
            "theme": item.get("theme") or "",
            "clip_tags": item["clip_tags"],
            "clip_names": item["clip_names"],
            "clip_ids": item["clip_ids"],
            "segments": item.get("segments") or [],
            "bgm_name": item["bgm_name"],
            "duration_sec": item["duration_sec"],
        }
        for item in plans
    ]
    _write_json(work_dir / "plan_preview.json", {"plans": preview})

    if plan_only:
        manifest = {
            "status": "completed",
            "progress": 100,
            "message": "镜头表已生成",
            "error": "",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "narration": narration,
            "subtitle_repair": "auto" if cover else "none",
            "width": cfg.width,
            "height": cfg.height,
            "fps": cfg.fps,
            "results": [],
            "plan_preview": preview,
            "plan_only": True,
        }
        _write_json(output_dir / "manifest.json", manifest)
        _write_json(work_dir / "manifest.json", manifest)
        _progress(work_dir, {"status": "completed", "progress": 100, "message": "镜头表已生成", "error": ""})
        return manifest

    results: list[dict] = []
    total = max(len(plans), 1)
    theme_counters: dict[str, int] = {}
    _progress(
        work_dir,
        {"status": "running", "progress": 5, "message": "正在按文案匹配镜头与背景音乐…", "error": ""},
    )

    for i, item in enumerate(plans):
        plan = item["plan"]
        theme_safe = item.get("theme_safe") or _sanitize_theme(item.get("theme") or "混剪")
        theme_counters[theme_safe] = theme_counters.get(theme_safe, 0) + 1
        dest = output_dir / f"{theme_safe}_{theme_counters[theme_safe]}.mp4"
        # Keep a stable work-tree name too, then copy/move to the ERP display name.

        def cb(pct: float, message: str, _i=i, _total=total) -> None:
            overall = 8 + ((_i + pct / 100.0) / _total) * 88
            _progress(
                work_dir,
                {
                    "status": "running",
                    "progress": int(min(96, max(8, overall))),
                    "message": f"第 {_i + 1}/{_total} 支：{message}",
                    "error": "",
                },
            )

        cb(0, f"开始渲染第 {i + 1} 支视频")
        render_plan(
            cfg,
            plan,
            dest,
            keep_temp=False,
            cover_subtitles=cover,
            narration=narration,
            progress_cb=cb,
        )
        if not dest.is_file() or dest.stat().st_size <= 0:
            raise ValidationError(f"成片未生成：{dest.name}")
        # Duration may have been extended to fit narration.
        item["duration_sec"] = float(plan.total_duration_sec)
        results.append(_manifest_result(item, dest, narration))

    manifest = {
        "status": "completed",
        "progress": 100,
        "message": "视频已生成",
        "error": "",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "narration": narration,
        "subtitle_repair": "auto" if cover else "none",
        "width": cfg.width,
        "height": cfg.height,
        "fps": cfg.fps,
        "results": results,
        "plan_preview": preview,
    }
    _write_json(output_dir / "manifest.json", manifest)
    _write_json(work_dir / "manifest.json", manifest)
    _progress(work_dir, {"status": "completed", "progress": 100, "message": "视频已生成", "error": ""})
    return manifest


def _load_job(path: Path) -> dict:
    if not path.is_file():
        raise ValidationError(f"找不到任务文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"任务 JSON 无法解析：{exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("任务 JSON 必须是一个对象。")
    return data


def _fail_manifest(work: Path | None, output: Path | None, error: str, code_hint: str = "failed") -> None:
    manifest = {
        "status": "failed",
        "progress": 100,
        "message": "混剪失败",
        "error": error,
        "results": [],
    }
    for folder in {p for p in (work, output) if p is not None}:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            _write_json(folder / "manifest.json", manifest)
            _write_json(folder / "progress.json", manifest)
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ERP AI 剪视频混剪引擎")
    parser.add_argument("--job", required=True, help="任务 JSON 路径")
    parser.add_argument("--config", default=None, help="可选 config.yaml（默认使用引擎自带配置）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    job_path = Path(args.job).expanduser()
    work_dir: Path | None = None
    output_dir: Path | None = None
    try:
        job = _load_job(job_path)
        if args.config:
            job["config_path"] = args.config
        work_raw = job.get("work_dir") or job.get("workDir")
        out_raw = job.get("output_dir") or job.get("outputDir")
        work_dir = Path(str(work_raw)).expanduser() if work_raw else job_path.parent
        output_dir = Path(str(out_raw)).expanduser() if out_raw else work_dir
        job["work_dir"] = str(work_dir)
        job["output_dir"] = str(output_dir)
        manifest = run_job(job)
        print(json.dumps({"status": manifest["status"], "results": len(manifest.get("results") or [])}, ensure_ascii=False))
        return 0
    except ValidationError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        _fail_manifest(work_dir, output_dir, str(exc) or "任务参数无效")
        return 2
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        _fail_manifest(work_dir, output_dir, "任务已中断")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{exc}", file=sys.stderr)
        traceback.print_exc()
        _fail_manifest(work_dir, output_dir, str(exc) or "渲染失败")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
