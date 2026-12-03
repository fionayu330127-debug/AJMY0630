"""Render a match plan to an H.264 + AAC MP4 with burned-in Japanese subtitles, BGM, and optional narration."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from auto_cut.caption_inpaint import inpaint_video
from auto_cut.config import AppConfig
from auto_cut.models import MatchPlan, SegmentMatch
from auto_cut.narration import (
    VOICE_LABELS,
    build_voice_track,
    normalize_narration,
    prepare_segment_narration,
    preflight_narration,
)
from auto_cut.subtitles import write_ass
from auto_cut.transitions import (
    clamp_fade_sec,
    group_parts_by_transitions,
    normalize_transition_type,
    plan_segment_transitions,
)
from auto_cut.validation import ValidationError, require_font


class RenderError(RuntimeError):
    pass


def ffmpeg_filter_path(path: Path | str) -> str:
    """Make a filesystem path safe inside an ffmpeg filter graph (Windows-friendly)."""
    path = Path(path).resolve()
    try:
        return path.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        text = path.as_posix().replace("'", r"\'").replace(":", r"\:")
        return f"'{text}'"


def run_ffmpeg(args: list[str], what: str) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        # Keep the tail — ffmpeg errors are usually at the end
        tail = "\n".join(err.splitlines()[-30:])
        raise RenderError(f"ffmpeg 失败（{what}）：\n{tail}")


def _cover_scale_filter(cfg: AppConfig) -> str:
    w, h, fps = cfg.width, cfg.height, cfg.fps
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={w}:{h},setsar=1,fps={fps},format={cfg.pix_fmt}"
    )


def _even(value: int) -> int:
    return int(value) - (int(value) % 2)


def detect_content_band(image, dark_thresh: int = 28, dark_ratio: float = 0.93, min_bar_px: int = 16) -> tuple[int, int]:
    """Return (y, h) of the non-letterbox picture in an already-scaled output frame.

    Source clips often arrive as 9:16 files that still contain a 16:9 / 4:3 picture
    with black bars. Burned-in captions then sit at the bottom of the *picture*,
    which can be around mid-frame — a fixed 76% box would miss them.
    """
    rgb = image.convert("RGB")
    width, height = rgb.size
    pixels = rgb.load()
    step = max(1, width // 360)
    min_bar = max(min_bar_px, int(round(height * 0.02)))

    def row_is_dark(y: int) -> bool:
        dark = total = 0
        for x in range(0, width, step):
            r, g, b = pixels[x, y]
            total += 1
            if r <= dark_thresh and g <= dark_thresh and b <= dark_thresh:
                dark += 1
        return total > 0 and (dark / total) >= dark_ratio

    y0 = 0
    while y0 < height and row_is_dark(y0):
        y0 += 1
    y1 = height
    while y1 > y0 and row_is_dark(y1 - 1):
        y1 -= 1
    top_bar = y0
    bot_bar = height - y1
    if top_bar < min_bar and bot_bar < min_bar:
        return 0, height
    if (y1 - y0) < height * 0.30:
        return 0, height
    if top_bar < min_bar:
        y0 = 0
    if bot_bar < min_bar:
        y1 = height
    return y0, y1 - y0


def _union_bands(bands: list[tuple[int, int]], frame_h: int) -> tuple[int, int]:
    if not bands:
        return 0, frame_h
    y0 = min(y for y, _h in bands)
    y1 = max(y + h for y, h in bands)
    y0 = max(0, y0)
    y1 = min(frame_h, y1)
    if y1 - y0 < frame_h * 0.30:
        return 0, frame_h
    return y0, y1 - y0


def cover_band_for_content(cfg: AppConfig, content_y: int, content_h: int) -> tuple[int, int]:
    """Cover the lower part of the active picture, leaving any lower letterbox clean."""
    frame_h = int(cfg.height)
    content_y = max(0, int(content_y))
    content_h = max(1, int(content_h))
    content_bottom = min(frame_h, content_y + content_h)
    frac = float(getattr(cfg, "cover_bottom_frac", 0.34) or 0.34)
    min_frac = float(getattr(cfg, "cover_min_frac", 0.18) or 0.18)
    frac = min(max(frac, min_frac), 0.45)
    raw_h = max(
        int(round(content_h * frac)),
        int(round(content_h * min_frac)),
        80 if frame_h >= 720 else 48,
    )
    raw_h = min(raw_h, int(content_h * 0.45), content_bottom - content_y)
    cover_y = _even(content_bottom - raw_h)
    cover_y = max(content_y, cover_y)
    cover_h = _even(content_bottom - cover_y)
    if cover_h < 8:
        return 0, 0
    return cover_y, cover_h


def _extract_scaled_frame(cfg: AppConfig, src: Path, dest: Path, start_sec: float, is_image: bool) -> Path | None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    vf = _cover_scale_filter(cfg)
    if is_image:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-loop", "1", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dest),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, start_sec):.3f}", "-i", str(src),
            "-vf", vf, "-frames:v", "1", str(dest),
        ]
    try:
        run_ffmpeg(cmd, f"取样帧 {src.name}")
    except RenderError:
        return None
    return dest if dest.is_file() else None


def detect_cover_band(cfg: AppConfig, src: Path, start_sec: float, duration: float, is_image: bool, work: Path) -> tuple[int, int]:
    """Sample 1–2 scaled frames and compute a content-aware cover band."""
    frame_h = int(cfg.height)
    samples: list[Path] = []
    offsets = [max(0.0, start_sec)]
    if not is_image and duration > 1.2:
        offsets.append(max(0.0, start_sec + min(duration * 0.45, duration - 0.05)))
    for i, off in enumerate(offsets):
        png = work / f"coverprobe-{i}.png"
        got = _extract_scaled_frame(cfg, src, png, off, is_image)
        if got is not None:
            samples.append(got)
    bands: list[tuple[int, int]] = []
    try:
        from PIL import Image
    except ImportError:
        Image = None  # type: ignore
    if Image is not None:
        for png in samples:
            try:
                with Image.open(png) as im:
                    bands.append(detect_content_band(im))
            except Exception:
                continue
    for png in samples:
        try:
            png.unlink()
        except OSError:
            pass
    content_y, content_h = _union_bands(bands, frame_h) if bands else (0, frame_h)
    return cover_band_for_content(cfg, content_y, content_h)


def _subtitle_cover_complex(
    cfg: AppConfig,
    input_label: str = "0:v",
    base_vf: str = "",
    cover_y: int | None = None,
    cover_h: int | None = None,
) -> str:
    """Blur + darken the source-caption band, then output [vout]. Requires -filter_complex."""
    w, h = cfg.width, cfg.height
    if cover_y is None or cover_h is None:
        cover_y, cover_h = cover_band_for_content(cfg, 0, h)
    y = _even(cover_y)
    ch = _even(cover_h)
    if ch < 8 or y < 0 or y + ch > h:
        # Fall back to the lower third of the full frame.
        y, ch = cover_band_for_content(cfg, 0, h)
        y, ch = _even(y), _even(ch)
    dark = float(getattr(cfg, "cover_darken", 0.42) or 0)
    dark = min(max(dark, 0.0), 0.75)
    radius = max(4, min(24, ch // 4))
    power = 8 if radius >= 10 else 5
    prefix = f"[{input_label}]{base_vf}," if base_vf else f"[{input_label}]"
    if dark > 0.01:
        overlay_label = "[cov]"
        tail = f";[cov]drawbox=x=0:y={y}:w={w}:h={ch}:color=black@{dark:.3f}:t=fill[vout]"
    else:
        overlay_label = "[vout]"
        tail = ""
    return (
        f"{prefix}split[main][tmp];"
        f"[tmp]crop={w}:{ch}:0:{y},boxblur={radius}:{power}[blur];"
        f"[main][blur]overlay=0:{y}{overlay_label}"
        f"{tail}"
    )


def _video_filter_args(
    cfg: AppConfig,
    cover_subtitles: bool,
    base_vf: str,
    cover_y: int | None = None,
    cover_h: int | None = None,
) -> list[str]:
    # Default cover is detect + inpaint after this scale pass.
    # The old wide band-blur is only used when cover_mode == "band".
    mode = str(getattr(cfg, "cover_mode", "inpaint") or "inpaint")
    if cover_subtitles and mode == "band":
        return [
            "-filter_complex",
            _subtitle_cover_complex(cfg, "0:v", base_vf, cover_y, cover_h),
            "-map",
            "[vout]",
        ]
    return ["-vf", base_vf]


def _ken_burns_filter(cfg: AppConfig, duration: float) -> str:
    w, h, fps = cfg.width, cfg.height, cfg.fps
    frames = max(int(round(duration * fps)), 1)
    # Oversized square-ish source so zoompan has room to punch in
    sw, sh = int(w * 1.25), int(h * 1.25)
    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={sw}:{sh},"
        f"zoompan=z='min(zoom+0.0012,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={w}x{h}:fps={fps},"
        f"setsar=1,format={cfg.pix_fmt}"
    )


def _encode_video_args(cfg: AppConfig, faster: bool = True) -> list[str]:
    preset = "ultrafast" if faster else cfg.preset
    return [
        "-c:v",
        cfg.video_codec,
        "-preset",
        preset,
        "-crf",
        str(cfg.crf),
        "-pix_fmt",
        cfg.pix_fmt,
        "-an",
    ]


def normalize_segment(
    cfg: AppConfig,
    seg: SegmentMatch,
    dest: Path,
    cover_subtitles: bool = False,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = Path(seg.asset_path)
    if not src.is_file():
        raise RenderError(f"素材文件不存在：{src}")
    duration = max(float(seg.duration_sec), 0.2)
    is_image = seg.asset_kind == "image" or src.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    start = 0.0 if is_image else max(0.0, float(seg.start_sec))
    cover_y = cover_h = None
    mode = str(getattr(cfg, "cover_mode", "inpaint") or "inpaint")
    if cover_subtitles and mode == "band":
        cover_y, cover_h = detect_cover_band(cfg, src, start, duration, is_image, dest.parent)

    if is_image:
        vf = _ken_burns_filter(cfg, duration)
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-loop",
            "1",
            "-framerate",
            str(cfg.fps),
            "-i",
            str(src),
            "-t",
            f"{duration:.3f}",
            *_video_filter_args(cfg, cover_subtitles, vf, cover_y, cover_h),
            *_encode_video_args(cfg),
            str(dest),
        ]
        try:
            run_ffmpeg(cmd, f"图片段 {src.name}")
        except RenderError:
            # zoompan can be picky; fall back to a static cropped still
            vf = _cover_scale_filter(cfg)
            cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-loop",
                "1",
                "-framerate",
                str(cfg.fps),
                "-i",
                str(src),
                "-t",
                f"{duration:.3f}",
                *_video_filter_args(cfg, cover_subtitles, vf, cover_y, cover_h),
                *_encode_video_args(cfg),
                str(dest),
            ]
            run_ffmpeg(cmd, f"图片段(静态回退) {src.name}")
        return _maybe_inpaint_segment(cfg, dest, cover_subtitles, duration)

    # Video: loop if shorter than needed, otherwise trim from start_sec
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-stream_loop",
        "-1",
        "-i",
        str(src),
        "-t",
        f"{duration:.3f}",
        *_video_filter_args(cfg, cover_subtitles, _cover_scale_filter(cfg), cover_y, cover_h),
        *_encode_video_args(cfg),
        str(dest),
    ]
    run_ffmpeg(cmd, f"视频段 {src.name}")
    return _maybe_inpaint_segment(cfg, dest, cover_subtitles, duration)


def _maybe_inpaint_segment(cfg: AppConfig, dest: Path, cover_subtitles: bool, duration: float) -> Path:
    """After scaling, detect caption glyphs and inpaint them. No-op if cover is off."""
    if not cover_subtitles:
        return dest
    mode = str(getattr(cfg, "cover_mode", "inpaint") or "inpaint")
    if mode != "inpaint":
        return dest
    if not dest.is_file():
        return dest
    preclean = dest.with_name(dest.stem + "-preclean.mp4")
    if preclean.exists():
        preclean.unlink()
    dest.replace(preclean)
    try:
        ok = inpaint_video(preclean, dest, cfg, work=dest.parent, duration=duration)
        if not ok:
            shutil.move(str(preclean), str(dest))
            return dest
    except Exception as exc:  # noqa: BLE001
        print(f"  警告：原片字幕修补失败，保留未修补画面：{exc}")
        if dest.is_file() and dest.stat().st_size > 0:
            pass
        elif preclean.is_file():
            if dest.exists():
                dest.unlink()
            shutil.move(str(preclean), str(dest))
        return dest
    finally:
        if preclean.exists():
            try:
                preclean.unlink()
            except OSError:
                pass
    return dest


def _concat_copy(cfg: AppConfig, parts: list[Path], dest: Path) -> Path:
    """Hard-cut join via the concat demuxer (stream copy)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    list_file = dest.with_suffix(".txt")
    lines = []
    for p in parts:
        # concat demuxer requires escaped single quotes
        escaped = str(p).replace("'", r"'\''")
        lines.append(f"file '{escaped}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_file),
        "-c",
        "copy",
        str(dest),
    ]
    run_ffmpeg(cmd, "拼接片段")
    return dest


def concat_segments(
    cfg: AppConfig,
    parts: list[Path],
    dest: Path,
    segments: list[SegmentMatch] | None = None,
) -> Path:
    """Join normalized parts. In auto mode each junction is cut or faded on its own."""
    if not parts:
        raise RenderError("没有可拼接的片段。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if len(parts) == 1:
        return _concat_copy(cfg, parts, dest)

    mode = normalize_transition_type(getattr(cfg, "transition_type", "auto"))
    fade = clamp_fade_sec(getattr(cfg, "fade_sec", 0.12))

    seg_list = segments
    if seg_list is not None and len(seg_list) != len(parts):
        seg_list = None

    if seg_list is not None:
        decisions = plan_segment_transitions(seg_list, fade_sec=fade, transition_type=mode)
    elif mode == "fade" and fade > 0:
        from auto_cut.media import probe_media
        from auto_cut.transitions import decide_junction_transition

        durs = [probe_media(p)[0] for p in parts]
        decisions = [
            decide_junction_transition(
                prev_duration_sec=durs[i - 1],
                next_duration_sec=durs[i],
                fade_sec=fade,
                transition_type="fade",
            )
            for i in range(1, len(parts))
        ]
    else:
        # auto/cut without metadata: cannot judge a change, so hard-cut
        decisions = ["cut"] * (len(parts) - 1)

    if not any(d == "fade" for d in decisions):
        return _concat_copy(cfg, parts, dest)
    return _concat_mixed(cfg, parts, dest, decisions, fade)


def _concat_mixed(
    cfg: AppConfig,
    parts: list[Path],
    dest: Path,
    decisions: list[str],
    fade: float,
) -> Path:
    """Hard-cut consecutive runs with concat, then xfade only between those runs."""
    groups = group_parts_by_transitions(parts, decisions)
    group_files: list[Path] = []
    for i, group in enumerate(groups):
        if len(group) == 1:
            group_files.append(group[0])
            continue
        gpath = dest.parent / f"{dest.stem}-group-{i:02d}.mp4"
        _concat_copy(cfg, group, gpath)
        group_files.append(gpath)
    return _concat_xfade(cfg, group_files, dest, fade=fade)


def _concat_xfade(
    cfg: AppConfig,
    parts: list[Path],
    dest: Path,
    fade: float | None = None,
) -> Path:
    fade = clamp_fade_sec(cfg.fade_sec if fade is None else fade)
    if fade <= 0 or len(parts) <= 1:
        return _concat_copy(cfg, parts, dest)
    # Build an xfade chain; durations must be known. We already encoded exact lengths
    # so we can use the match plan durations via ffprobe-less timing from file names? Better probe.
    from auto_cut.media import probe_media

    durs = [probe_media(p)[0] for p in parts]
    inputs: list[str] = []
    for p in parts:
        inputs.extend(["-i", str(p)])
    filters = []
    current_label = "[0:v]"
    acc = durs[0]
    last = "0:v"
    for i in range(1, len(parts)):
        out = f"v{i}"
        offset = max(acc - fade, 0)
        filters.append(
            f"{current_label}[{i}:v]xfade=transition=fade:duration={fade:.3f}:offset={offset:.3f}[{out}]"
        )
        current_label = f"[{out}]"
        acc = acc + durs[i] - fade
        last = out
    filter_complex = ";".join(filters)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        f"[{last}]",
        *_encode_video_args(cfg, faster=True),
        str(dest),
    ]
    run_ffmpeg(cmd, "淡入淡出拼接")
    return dest


def mux_subs_and_bgm(
    cfg: AppConfig,
    video: Path,
    ass_path: Path,
    bgm_path: Path,
    duration: float,
    dest: Path,
    voice_path: Path | None = None,
) -> Path:
    font = require_font(cfg)
    fonts_dir = cfg.fonts_dir if cfg.fonts_dir.is_dir() else font.parent

    # Run from the temp dir so the ass= filter path has no special chars
    work = video.parent
    ass_local = work / "subs.ass"
    if ass_path.resolve() != ass_local.resolve():
        shutil.copy2(ass_path, ass_local)

    vf = f"ass={ffmpeg_filter_path(ass_local)}:fontsdir={ffmpeg_filter_path(fonts_dir)}"
    fade_in = max(0.0, cfg.bgm_fade_in_sec)
    fade_out = max(0.0, cfg.bgm_fade_out_sec)
    fo_start = max(0.0, duration - fade_out)
    # Narration uses a constant quieter BGM bed (no ducking). Off keeps the normal BGM level.
    bgm_vol = float(cfg.bgm_volume)
    if voice_path is not None:
        bgm_vol = float(getattr(cfg, "narration_bgm_volume", 0.18) or 0.18)
    bgm_af = (
        f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d={fade_in:.3f},"
        f"afade=t=out:st={fo_start:.3f}:d={fade_out:.3f},"
        f"volume={bgm_vol},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video),
        "-stream_loop",
        "-1",
        "-i",
        str(bgm_path),
    ]
    if voice_path is not None:
        vvol = float(getattr(cfg, "narration_voice_volume", 1.0) or 1.0)
        # Constant mix: BGM stays at narration_bgm_volume for the whole video.
        acomplex = (
            f"[1:a]{bgm_af}[bgm];"
            f"[2:a]atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,"
            f"volume={vvol},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[voice];"
            f"[bgm][voice]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={duration:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[aout]"
        )
        cmd.extend([
            "-i", str(voice_path),
            "-vf", vf,
            "-filter_complex", acomplex,
            "-map", "0:v:0",
            "-map", "[aout]",
        ])
        what = f"烧录字幕并混入朗读与背景音乐 {dest.name}"
    else:
        cmd.extend([
            "-vf", vf,
            "-af", bgm_af,
            "-map", "0:v:0",
            "-map", "1:a:0",
        ])
        what = f"烧录字幕并混音 {dest.name}"
    cmd.extend([
        "-c:v",
        cfg.video_codec,
        "-preset",
        cfg.preset,
        "-crf",
        str(cfg.crf),
        "-pix_fmt",
        cfg.pix_fmt,
        "-c:a",
        cfg.audio_codec,
        "-b:a",
        cfg.audio_bitrate,
        "-ar",
        "44100",
        "-ac",
        "2",
        "-t",
        f"{duration:.3f}",
        "-movflags",
        cfg.movflags,
        str(dest),
    ])
    run_ffmpeg(cmd, what)
    return dest


def render_plan(
    cfg: AppConfig,
    plan: MatchPlan,
    dest: Path,
    keep_temp: bool = False,
    cover_subtitles: bool = False,
    narration: str = "off",
    progress_cb=None,
) -> Path:
    if not Path(plan.bgm_path).is_file():
        raise ValidationError(f"BGM 文件不存在：{plan.bgm_path}")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.parent / f".tmp-{plan.script_id}"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    gender = normalize_narration(narration)

    def _report(pct: float, message: str) -> None:
        if progress_cb is not None:
            progress_cb(pct, message)

    try:
        voice_path = None
        if gender != "off":
            label = VOICE_LABELS.get(gender, "朗读")
            _report(4, f"正在生成日语朗读（{label}）…")
            preflight_narration(cfg)
            clips, extended = prepare_segment_narration(cfg, plan.segments, gender, work)
            plan.total_duration_sec = sum(float(s.duration_sec) for s in plan.segments)
            if extended:
                print(f"    朗读略长于设定时长，已延长成片至 {plan.total_duration_sec:.2f} 秒以免截断")
            voice_path = work / "narration.wav"
            build_voice_track(clips, plan.total_duration_sec, voice_path)

        parts: list[Path] = []
        nseg = max(len(plan.segments), 1)
        for i, seg in enumerate(plan.segments):
            part = work / f"seg_{i:02d}.mp4"
            print(f"    片段 {i + 1}/{len(plan.segments)}  {seg.role} ← {Path(seg.asset_path).name}")
            _report(8 + 70 * i / nseg, f"正在处理片段 {i + 1}/{nseg}（{seg.role}）")
            normalize_segment(cfg, seg, part, cover_subtitles=cover_subtitles)
            parts.append(part)
        concat_path = work / "concat.mp4"
        _report(82, "正在拼接片段")
        concat_segments(cfg, parts, concat_path, segments=plan.segments)
        ass_path = work / "subs.ass"
        write_ass(ass_path, cfg, plan=plan)
        if voice_path is not None:
            _report(90, "正在烧录字幕，并混入朗读与背景音乐")
        else:
            _report(90, "正在烧录字幕并混入背景音乐")
        mux_subs_and_bgm(
            cfg,
            concat_path,
            ass_path,
            Path(plan.bgm_path),
            plan.total_duration_sec,
            dest,
            voice_path=voice_path,
        )
    finally:
        if not keep_temp and work.exists():
            shutil.rmtree(work, ignore_errors=True)
    if not dest.is_file():
        raise RenderError(f"成片未生成：{dest}")
    return dest
