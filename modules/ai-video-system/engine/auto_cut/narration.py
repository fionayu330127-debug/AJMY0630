"""Japanese narration for mix-cut videos (edge-tts neural voices).

Default is off. When enabled, each subtitle segment is spoken with a Japanese
male (Keita) or female (Nanami) voice, then mixed over a constant, quieter BGM bed (no ducking).
Requires a network connection to Microsoft's edge TTS endpoint. Failures raise
NarrationError instead of producing a silent "narrated" file.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from auto_cut.config import AppConfig
from auto_cut.models import SegmentMatch
from auto_cut.validation import ValidationError

VOICES = {
    "female": "ja-JP-NanamiNeural",
    "male": "ja-JP-KeitaNeural",
}
VOICE_LABELS = {"female": "女声", "male": "男声"}


class NarrationError(ValidationError):
    """Raised when the user asked for narration but speech cannot be generated."""


def normalize_narration(mode: Any = None, voice: Any = None) -> str:
    """Return 'off', 'female', or 'male'."""
    raw_mode = str(mode or "off").strip().lower()
    raw_voice = str(voice or "female").strip().lower()
    if raw_mode in {"", "off", "none", "no", "false", "0", "不朗读"}:
        return "off"
    if raw_mode in {"male", "男", "男声", "keita"}:
        return "male"
    if raw_mode in {"female", "女", "女声", "nanami"}:
        return "female"
    if raw_mode in {"on", "true", "yes", "1", "朗读", "narrate", "narration"}:
        if raw_voice in {"male", "男", "男声", "keita"}:
            return "male"
        return "female"
    if raw_voice in {"male", "女声"}:
        # ignore; mode wasn't on
        pass
    return "off" if raw_mode not in {"female", "male"} else raw_mode


def voice_name(cfg: AppConfig, gender: str) -> str:
    if gender == "male":
        return str(getattr(cfg, "narration_male_voice", "") or VOICES["male"])
    return str(getattr(cfg, "narration_female_voice", "") or VOICES["female"])


def probe_audio_duration(path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        raw = subprocess.check_output(cmd, text=True)
        data = json.loads(raw)
        return float(data["format"]["duration"])
    except Exception as exc:  # noqa: BLE001
        raise NarrationError(f"朗读失败：无法读取语音文件时长（{path.name}）。") from exc


def _run_async(coro, timeout: float):
    """Run a coroutine from sync code, even if a loop is already running."""

    async def wrapped():
        return await asyncio.wait_for(coro, timeout)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(wrapped())

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(wrapped())).result(timeout=timeout + 5)


def preflight_narration(cfg: AppConfig | None = None, timeout: float = 20.0) -> str:
    """Verify edge-tts is installed and the Japanese voice service is reachable."""
    try:
        import edge_tts  # noqa: F401
    except ImportError as exc:
        raise NarrationError(
            "朗读失败：未安装 edge-tts。请在工作台目录运行 pip install -r requirements.txt 后重试。"
        ) from exc

    async def _ping():
        import edge_tts

        voices = await edge_tts.list_voices()
        names = {str(v.get("ShortName") or "") for v in voices}
        return names

    try:
        names = _run_async(_ping(), timeout)
    except Exception as exc:  # noqa: BLE001
        raise NarrationError(
            "朗读失败：无法连接到日语语音服务，请检查网络后重试。"
        ) from exc

    needed = {
        voice_name(cfg, "female") if cfg else VOICES["female"],
        voice_name(cfg, "male") if cfg else VOICES["male"],
    }
    missing = [n for n in needed if n not in names]
    if missing:
        raise NarrationError(
            "朗读失败：语音服务可用，但未找到日语音色 " + " / ".join(missing) + "。"
        )
    return "ok"


def synthesize_line(
    text: str,
    voice: str,
    dest: Path,
    rate: str = "+0%",
    timeout: float = 45.0,
) -> float:
    """Synthesize one line to dest (mp3) and return its duration in seconds."""
    text = (text or "").strip()
    if not text:
        raise NarrationError("朗读失败：文案为空，无法生成语音。")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    async def _save():
        import edge_tts

        communicate = edge_tts.Communicate(text, voice, rate=rate)
        await communicate.save(str(dest))

    try:
        _run_async(_save(), timeout)
    except NarrationError:
        raise
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        if "timeout" in msg.lower() or isinstance(exc, asyncio.TimeoutError):
            raise NarrationError("朗读失败：语音生成超时，请稍后重试。") from exc
        raise NarrationError(
            "朗读失败：无法生成日语语音，请检查网络后重试。"
        ) from exc

    if not dest.is_file() or dest.stat().st_size < 200:
        raise NarrationError("朗读失败：语音文件未生成或为空，请检查网络后重试。")
    return probe_audio_duration(dest)


def prepare_segment_narration(
    cfg: AppConfig,
    segments: list[SegmentMatch],
    gender: str,
    work: Path,
) -> tuple[list[tuple[float, Path]], bool]:
    """Synthesize speech for each subtitle segment.

    Speech starts when the matching subtitle appears. If a line is slightly
    longer than its slot, rate is increased up to narration_max_rate_pct.
    If it would still be cut off, that segment (and the video) is extended.
    Returns ([(start_sec, clip_path), ...], extended).
    """
    voice = voice_name(cfg, gender)
    max_rate = float(getattr(cfg, "narration_max_rate_pct", 20) or 20)
    tail = float(getattr(cfg, "narration_tail_pad_sec", 0.25) or 0.25)
    timeout = float(getattr(cfg, "narration_timeout_sec", 45) or 45)
    extended = False
    clips: list[tuple[float, Path]] = []
    t = 0.0
    for i, seg in enumerate(segments):
        text = (seg.text or "").strip()
        start = t
        slot = max(float(seg.duration_sec), 0.4)
        if not text:
            t += slot
            continue
        dest0 = work / f"narration_{i:02d}.mp3"
        natural = synthesize_line(text, voice, dest0, rate="+0%", timeout=timeout)
        available = max(slot - tail, 0.4)
        dest = dest0
        spoken = natural
        if natural > available + 0.05:
            need_pct = (natural / available - 1.0) * 100.0
            rate_pct = min(max_rate, max(0.0, need_pct))
            rate = f"+{int(round(rate_pct))}%"
            dest = work / f"narration_{i:02d}_fast.mp3"
            spoken = synthesize_line(text, voice, dest, rate=rate, timeout=timeout)
        if spoken > available + 0.05:
            new_slot = spoken + tail
            seg.duration_sec = new_slot
            slot = new_slot
            extended = True
        clips.append((start, dest))
        t += slot
    return clips, extended


def build_voice_track(
    clips: list[tuple[float, Path]],
    duration: float,
    dest: Path,
) -> Path:
    """Lay segment clips onto a silent stereo 44.1 kHz timeline of `duration` seconds."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    duration = max(float(duration), 0.5)
    if not clips:
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=44100:cl=stereo",
            "-t",
            f"{duration:.3f}",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ]
        subprocess.check_call(cmd)
        return dest

    inputs: list[str] = [
        "-f", "lavfi", "-t", f"{duration:.3f}",
        "-i", "anullsrc=r=44100:cl=stereo",
    ]
    filters: list[str] = []
    labels: list[str] = ["[0:a]"]
    for i, (start, path) in enumerate(clips):
        inputs.extend(["-i", str(path)])
        delay_ms = max(0, int(round(start * 1000)))
        lab = f"v{i}"
        idx = i + 1  # 0 is the silent bed
        filters.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms}:all=1[{lab}]"
        )
        labels.append(f"[{lab}]")
    filters.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:dropout_transition=0:normalize=0,"
        f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[aout]"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[aout]",
        "-t",
        f"{duration:.3f}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(dest),
    ]
    try:
        subprocess.check_call(cmd)
    except subprocess.CalledProcessError as exc:
        raise NarrationError("朗读失败：无法拼接语音轨道。") from exc
    if not dest.is_file():
        raise NarrationError("朗读失败：语音轨道未生成。")
    return dest
