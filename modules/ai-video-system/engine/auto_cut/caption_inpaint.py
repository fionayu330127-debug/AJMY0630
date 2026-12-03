"""Detect overlaid on-screen captions/titles and inpaint them from nearby pixels.

Default cover path for the workbench: find burned-in overlay typography
(horizontal, high-contrast or outlined titles and subtitles, including Chinese)
anywhere in the active picture, mask those glyphs, then reconstruct the
background. Text that looks like print on a product (rotated, on a textured
object, without typical subtitle outlines) is left alone when possible.
"""

from __future__ import annotations

import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - optional at import time
    cv2 = None  # type: ignore[assignment]


class CaptionInpaintError(RuntimeError):
    pass


def opencv_available() -> bool:
    return cv2 is not None and hasattr(cv2, "inpaint")


def _cfg_get(cfg: Any, name: str, default):
    if cfg is None:
        return default
    return getattr(cfg, name, default)


def content_band_bgr(
    frame: np.ndarray,
    dark_thresh: int = 28,
    dark_ratio: float = 0.93,
    min_bar_frac: float = 0.02,
) -> tuple[int, int]:
    """Return (y, h) of the non-letterbox picture in a BGR frame."""
    h, _w = frame.shape[:2]
    maxc = frame.max(axis=2)
    dark_rows = (maxc <= dark_thresh).mean(axis=1) >= dark_ratio
    y0 = 0
    while y0 < h and dark_rows[y0]:
        y0 += 1
    y1 = h
    while y1 > y0 and dark_rows[y1 - 1]:
        y1 -= 1
    min_bar = max(16, int(round(h * min_bar_frac)))
    if y0 < min_bar and (h - y1) < min_bar:
        return 0, h
    if (y1 - y0) < h * 0.30:
        return 0, h
    if y0 < min_bar:
        y0 = 0
    if (h - y1) < min_bar:
        y1 = h
    return y0, y1 - y0


def _axis_align_deviation(pts: np.ndarray) -> float:
    """Smallest angle in degrees between a component's min-area rect and the axes."""
    if cv2 is None or len(pts) < 20:
        return 0.0
    _c, _size, ang = cv2.minAreaRect(pts.astype(np.float32))
    a = abs(float(ang)) % 90.0
    return min(a, 90.0 - a)


def _overlay_score(
    frame: np.ndarray,
    stroke: np.ndarray,
    box: tuple[int, int, int, int],
    content_h: int,
) -> tuple[bool, float, dict]:
    """Score a candidate as overlaid typography vs print on a physical object."""
    h, w = frame.shape[:2]
    x, y, ww, hh = box
    aspect = ww / max(hh, 1)
    wfrac = ww / max(w, 1)
    hfrac = hh / max(content_h, 1)
    geo_ok = aspect >= 2.0 and 0.10 <= wfrac <= 0.98 and 0.010 <= hfrac <= 0.22 and hh >= 14
    info = {
        "aspect": aspect,
        "wfrac": wfrac,
        "hfrac": hfrac,
        "angle": 0.0,
        "outline": 0.0,
        "bg_std": 0.0,
        "edge": 0.0,
        "center_off": abs((x + ww / 2.0) - w / 2.0) / max(w, 1),
        "bright": 0.0,
    }
    if not geo_ok or cv2 is None:
        return False, -99.0, info

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    sub_stroke = stroke[y : y + hh, x : x + ww]
    ys, xs = np.where(sub_stroke > 0)
    if ys.size >= 20:
        info["angle"] = _axis_align_deviation(np.stack([xs, ys], axis=1))

    sub_gray = gray[y : y + hh, x : x + ww]
    bright = sub_gray >= 190
    dark = sub_gray < 90
    dil_b = cv2.dilate(bright.astype(np.uint8) * 255, np.ones((5, 5), np.uint8))
    info["outline"] = float(((dark) & (dil_b > 0)).sum() / max(int(bright.sum()), 1))
    info["bright"] = float(bright.mean())

    pad = 18
    y0, y1 = max(0, y - pad), min(h, y + hh + pad)
    x0, x1 = max(0, x - pad), min(w, x + ww + pad)
    bg = stroke[y0:y1, x0:x1] == 0
    if int(bg.sum()) > 30:
        lab = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2LAB)
        info["bg_std"] = float(np.std(lab[bg], axis=0).mean())
        edges = cv2.Canny(gray[y0:y1, x0:x1], 60, 160)
        info["edge"] = float((edges[bg] > 0).mean())

    score = 0.0
    score += 1.2 if info["angle"] < 8 else (0.3 if info["angle"] < 15 else -1.5)
    score += 1.4 if info["outline"] > 0.25 else (0.4 if info["outline"] > 0.10 else -0.2)
    score += 0.8 if info["bg_std"] < 18 else (0.2 if info["bg_std"] < 28 else -0.8)
    score += 0.6 if info["edge"] < 0.08 else (0.0 if info["edge"] < 0.14 else -0.9)
    score += 0.5 if info["center_off"] < 0.22 else (0.0 if info["center_off"] < 0.32 else -0.4)
    # Overlay typography is typically bright (white/yellow) and/or has a dark 描边.
    # Dark ink without an outline is much more like print on a box or label.
    if info["bright"] < 0.08 and info["outline"] < 0.12:
        score -= 2.0
    elif info["bright"] > 0.15:
        score += 0.4
    score += 0.3 if wfrac >= 0.22 else 0.0
    return True, score, info


def _subtitle_components(
    frame: np.ndarray,
    content_y: int,
    content_h: int,
    cfg: Any = None,
    search_band: tuple[int, int] | None = None,
) -> tuple[np.ndarray, list[tuple[int, int, int, int]]]:
    """Return a stroke image (full-frame) and overlay-caption bounding boxes."""
    if cv2 is None:
        h, w = frame.shape[:2]
        return np.zeros((h, w), np.uint8), []

    h, w = frame.shape[:2]
    # Search almost the whole active picture so mid-frame titles are included.
    search_top = float(_cfg_get(cfg, "cover_search_top_frac", 0.04))
    if search_band is not None:
        y_lo, y_hi = search_band
    else:
        y_lo = content_y + int(content_h * search_top)
        y_hi = content_y + content_h
    y_lo = max(0, min(h - 1, int(y_lo)))
    y_hi = max(y_lo + 1, min(h, int(y_hi)))

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    roi = gray[y_lo:y_hi, :]
    if roi.size == 0:
        return np.zeros((h, w), np.uint8), []

    _, bright = cv2.threshold(roi, 190, 255, cv2.THRESH_BINARY)
    tophat = cv2.morphologyEx(
        roi, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (21, 7))
    )
    _, th = cv2.threshold(tophat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    comb = cv2.bitwise_or(bright, th)
    comb = cv2.morphologyEx(comb, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 5)))
    comb = cv2.morphologyEx(comb, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 2)))
    # Dark outline pixels hugging bright glyphs (typical 描边字幕 / 标题).
    dil = cv2.dilate(bright, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    dark_near = ((roi < 90) & (dil > 0)).astype(np.uint8) * 255
    stroke = cv2.bitwise_or(comb, dark_near)
    stroke = cv2.morphologyEx(stroke, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (17, 7)))

    full = np.zeros((h, w), np.uint8)
    full[y_lo:y_hi] = stroke

    _n, _labels, stats, _ = cv2.connectedComponentsWithStats(stroke, 8)
    score_min = float(_cfg_get(cfg, "cover_overlay_score_min", 1.2) or 1.2)
    kept: list[tuple[int, int, int, int]] = []
    for i in range(1, stats.shape[0]):
        x, y, ww, hh, area = (int(v) for v in stats[i])
        if area < 80 or hh < 12:
            continue
        box = (x, y_lo + y, ww, hh)
        geo_ok, score, _info = _overlay_score(frame, full, box, content_h)
        if geo_ok and score >= score_min:
            kept.append(box)
    return full, kept


def detect_subtitle_mask(
    frame: np.ndarray,
    cfg: Any = None,
    content: tuple[int, int] | None = None,
    search_band: tuple[int, int] | None = None,
) -> np.ndarray:
    """Binary mask (uint8 0/255) covering detected overlay glyphs, dilated by line height."""
    h, w = frame.shape[:2]
    if not opencv_available():
        return np.zeros((h, w), np.uint8)
    if content is None:
        content = content_band_bgr(frame)
    content_y, content_h = content
    stroke, boxes = _subtitle_components(frame, content_y, content_h, cfg, search_band)
    if not boxes:
        return np.zeros((h, w), np.uint8)
    boxmask = np.zeros((h, w), np.uint8)
    for x, y, ww, hh in boxes:
        y0 = max(0, y)
        y1 = min(h, y + hh)
        x0 = max(0, x)
        x1 = min(w, x + ww)
        boxmask[y0:y1, x0:x1] = 255
    tight = cv2.bitwise_and(stroke, boxmask)
    base_rad = int(_cfg_get(cfg, "cover_dilate_px", 7) or 7)
    out = np.zeros_like(tight)
    for x, y, ww, hh in boxes:
        rad = int(max(base_rad, min(18, hh * 0.18)))
        part = np.zeros_like(tight)
        y0, y1 = max(0, y), min(h, y + hh)
        x0, x1 = max(0, x), min(w, x + ww)
        part[y0:y1, x0:x1] = tight[y0:y1, x0:x1]
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (rad * 2 + 1, rad * 2 + 1))
        out = cv2.bitwise_or(out, cv2.dilate(part, k))
    if int(out.max()) == 0:
        rad = max(3, min(base_rad, 15))
        out = cv2.dilate(tight, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (rad, max(3, rad - 2))))
    return out


def inpaint_frame(frame: np.ndarray, mask: np.ndarray, cfg: Any = None) -> np.ndarray:
    """Fill masked overlay pixels from neighboring rows, then blend the edges."""
    if not opencv_available() or mask is None or int(mask.max()) == 0:
        return frame
    radius = int(_cfg_get(cfg, "cover_inpaint_radius", 5) or 5)
    radius = max(2, min(radius, 15))
    if mask.dtype != np.uint8:
        mask = mask.astype(np.uint8)
    if mask.ndim == 3:
        mask = mask[:, :, 0]

    n_cc, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    out = frame.copy().astype(np.float32)
    h, w = frame.shape[:2]
    for i in range(1, n_cc):
        x, y, ww, hh, _area = (int(v) for v in stats[i])
        pad = max(20, radius * 4, hh // 3)
        y0, y1 = max(0, y - pad), min(h, y + hh + pad)
        x0, x1 = max(0, x - pad), min(w, x + ww + pad)
        cm = (labels[y0:y1, x0:x1] == i).astype(np.uint8) * 255
        crop = frame[y0:y1, x0:x1].astype(np.float32)
        filled = crop.copy()
        rows_m = cm.max(axis=1) > 0
        unmasked = np.where(~rows_m)[0]
        for r in np.where(rows_m)[0]:
            cols = np.where(cm[r] > 0)[0]
            if cols.size == 0:
                continue
            above = unmasked[unmasked < r]
            below = unmasked[unmasked > r]
            if above.size and below.size:
                r0, r1 = int(above[-1]), int(below[0])
                t = (r - r0) / max(r1 - r0, 1)
                filled[r, cols] = (1.0 - t) * crop[r0, cols] + t * crop[r1, cols]
            elif above.size:
                filled[r, cols] = crop[int(above[-1]), cols]
            elif below.size:
                filled[r, cols] = crop[int(below[0]), cols]
        # Telea only on a thin ring so the filled interior is not re-smeared.
        er = cv2.erode(cm, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
        ring = cv2.subtract(cm, er)
        if int(ring.max()) > 0:
            src_u = np.clip(filled, 0, 255).astype(np.uint8)
            blended = cv2.inpaint(src_u, ring, radius, cv2.INPAINT_TELEA)
            filled = blended.astype(np.float32)
        out[y0:y1, x0:x1] = np.where(cm[..., None] > 0, filled, out[y0:y1, x0:x1])
    return np.clip(out, 0, 255).astype(np.uint8)


def _extract_frame_bgr(src: Path, dest: Path, time_sec: float) -> np.ndarray | None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, time_sec):.3f}",
        "-i",
        str(src),
        "-frames:v",
        "1",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not dest.is_file():
        return None
    frame = cv2.imread(str(dest))
    try:
        dest.unlink()
    except OSError:
        pass
    return frame


def plan_caption_bands(
    src: Path,
    duration: float,
    cfg: Any = None,
    work: Path | None = None,
    sample_count: int = 8,
) -> dict | None:
    """Sample a few frames and return a stable caption search band, or None if nothing found."""
    if not opencv_available():
        return None
    duration = max(float(duration), 0.2)
    n = max(3, min(int(sample_count), 12))
    # Skip the very first/last instant (fades, cuts).
    start = min(0.12, duration * 0.08)
    end = max(start, duration - 0.08)
    times = [start + (end - start) * i / max(n - 1, 1) for i in range(n)]
    work = Path(work) if work is not None else src.parent
    work.mkdir(parents=True, exist_ok=True)

    boxes_all: list[tuple[int, int, int, int]] = []
    content: tuple[int, int] | None = None
    shape = None
    sampled = 0
    sample_hits = 0
    union_mask: np.ndarray | None = None
    for i, t in enumerate(times):
        png = work / f"cap-sample-{i}.png"
        frame = _extract_frame_bgr(src, png, t)
        if frame is None:
            continue
        sampled += 1
        shape = frame.shape[:2]
        if content is None:
            content = content_band_bgr(frame)
        mask = detect_subtitle_mask(frame, cfg, content=content)
        if int(mask.max()) > 0:
            sample_hits += 1
            union_mask = mask if union_mask is None else cv2.bitwise_or(union_mask, mask)
            _stroke, boxes = _subtitle_components(frame, content[0], content[1], cfg)
            boxes_all.extend(boxes)

    min_hits = 2 if sampled >= 4 else 1
    if not boxes_all or content is None or shape is None or sample_hits < min_hits:
        return None

    # Require the caption to show up on a reasonable share of samples (stable burn-in).
    # We don't have per-sample grouping here; treat any detection as a hit by y-overlap later.
    ys = [y for _x, y, _w, hh in boxes_all]
    bottoms = [y + hh for _x, y, _w, hh in boxes_all]
    y0 = max(0, min(ys) - 16)
    y1 = min(shape[0], max(bottoms) + 16)
    if y1 - y0 < 8:
        return None
    return {
        "content": content,
        "search_band": (y0, y1),
        "hits": sample_hits,
        "sampled": sampled,
        "shape": shape,
        "union_mask": union_mask,
    }


def _ffmpeg_run(args: list[str], what: str) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-30:])
        raise CaptionInpaintError(f"ffmpeg 失败（{what}）：\n{tail}")


def inpaint_video(
    src: Path,
    dest: Path,
    cfg: Any,
    work: Path | None = None,
    duration: float | None = None,
) -> bool:
    """Rewrite *src* to *dest* with detected captions inpainted.

    Returns True if the output was written (even if some frames had no mask).
    Returns False if OpenCV is missing or no caption-like text was found, in
    which case the caller should keep the original file.
    """
    src = Path(src)
    dest = Path(dest)
    if not src.is_file():
        raise CaptionInpaintError(f"找不到待修补视频：{src}")
    if not opencv_available():
        print("  提示：未安装 OpenCV（opencv-python-headless），跳过原片字幕修补。")
        return False

    from auto_cut.media import probe_media

    dur, width, height = probe_media(src)
    if duration is None:
        duration = dur or 0.0
    fps = float(_cfg_get(cfg, "fps", 30) or 30)
    work = Path(work) if work is not None else dest.parent
    work.mkdir(parents=True, exist_ok=True)

    plan = plan_caption_bands(src, duration or dur or 1.0, cfg, work=work)
    if plan is None:
        print("  未检测到典型原片字幕，保留原画面。")
        return False

    content = plan["content"]
    search_band = plan["search_band"]
    fixed_mask = plan.get("union_mask")
    temporal = int(_cfg_get(cfg, "cover_temporal_window", 3) or 3)
    temporal = max(1, min(temporal, 7))
    if temporal % 2 == 0:
        temporal += 1

    frame_w = int(width or _cfg_get(cfg, "width", 1080))
    frame_h = int(height or _cfg_get(cfg, "height", 1920))
    frame_bytes = frame_w * frame_h * 3

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest if dest.resolve() != src.resolve() else work / (dest.stem + "-inpainted.mp4")

    dec = subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    enc = subprocess.Popen(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{frame_w}x{frame_h}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-an",
            "-c:v",
            str(_cfg_get(cfg, "video_codec", "libx264")),
            "-preset",
            "ultrafast",
            "-crf",
            str(_cfg_get(cfg, "crf", 20)),
            "-pix_fmt",
            str(_cfg_get(cfg, "pix_fmt", "yuv420p")),
            "-movflags",
            "+faststart",
            str(tmp_out),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert dec.stdout is not None and enc.stdin is not None

    # Prefer a stable union mask from sampled frames (typical burned-in captions
    # stay put). This avoids per-frame flicker and is much faster.
    if fixed_mask is not None and fixed_mask.shape[:2] != (frame_h, frame_w):
        fixed_mask = cv2.resize(fixed_mask, (frame_w, frame_h), interpolation=cv2.INTER_NEAREST)
        _, fixed_mask = cv2.threshold(fixed_mask, 127, 255, cv2.THRESH_BINARY)

    window: deque[np.ndarray] = deque(maxlen=temporal)
    pending: deque[np.ndarray] = deque()
    half = temporal // 2
    frames_done = 0
    inpainted = 0
    try:
        while True:
            raw = dec.stdout.read(frame_bytes)
            if not raw or len(raw) < frame_bytes:
                break
            frame = np.frombuffer(raw, dtype=np.uint8).copy().reshape((frame_h, frame_w, 3))
            if fixed_mask is not None:
                out = inpaint_frame(frame, fixed_mask, cfg)
                inpainted += 1
                enc.stdin.write(out.tobytes())
                frames_done += 1
                continue
            mask = detect_subtitle_mask(frame, cfg, content=content, search_band=search_band)
            window.append(mask)
            pending.append(frame)
            if len(pending) < half + 1:
                continue
            combo = window[0]
            for m in list(window)[1:]:
                combo = cv2.bitwise_or(combo, m)
            out = pending[0]
            if int(combo.max()) > 0:
                out = inpaint_frame(out, combo, cfg)
                inpainted += 1
            enc.stdin.write(out.tobytes())
            pending.popleft()
            frames_done += 1

        while pending:
            combo = window[0] if window else None
            for m in list(window)[1:]:
                combo = cv2.bitwise_or(combo, m)
            out = pending.popleft()
            if combo is not None and int(combo.max()) > 0:
                out = inpaint_frame(out, combo, cfg)
                inpainted += 1
            enc.stdin.write(out.tobytes())
            frames_done += 1
            if window:
                window.popleft()
    finally:
        try:
            enc.stdin.close()
        except Exception:
            pass
        dec_ret = dec.wait(timeout=30)
        enc_ret = enc.wait(timeout=120)

    if dec_ret not in (0, None) and dec_ret != 0:
        err = (dec.stderr.read() if dec.stderr else b"").decode("utf-8", "replace")
        raise CaptionInpaintError(f"读取视频帧失败：\n{err[-1500:]}")
    if enc_ret != 0:
        err = (enc.stderr.read() if enc.stderr else b"").decode("utf-8", "replace")
        raise CaptionInpaintError(f"写出修补视频失败：\n{err[-1500:]}")
    if frames_done == 0 or not tmp_out.is_file():
        raise CaptionInpaintError("字幕修补未写出任何帧。")

    if tmp_out.resolve() != dest.resolve():
        shutil.move(str(tmp_out), str(dest))
    print(f"  已修补原片字幕：{inpainted}/{frames_done} 帧（仅处理识别到的文字区域）")
    return True


def inpaint_image_file(src: Path, dest: Path, cfg: Any = None) -> bool:
    """Inpaint a still image; returns False if nothing was detected."""
    if not opencv_available():
        return False
    frame = cv2.imread(str(src))
    if frame is None:
        return False
    mask = detect_subtitle_mask(frame, cfg)
    if int(mask.max()) == 0:
        return False
    out = inpaint_frame(frame, mask, cfg)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dest), out)
    return True
