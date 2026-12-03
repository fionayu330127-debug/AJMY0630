"""Build ASS subtitles for Japanese / Chinese short-form product ads."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from auto_cut.config import AppConfig
from auto_cut.models import MatchPlan, Script

# JIS X 4051 行頭禁則: a line must not start with these.
_LINE_START_KINSOKU = set(
    "、。，．,.,・：:；;！!？?"
    "）)］]〕】｝}」』〉》’”"
    "ー〜～〃々ぁぃぅぇぉっゃゅょゎゕゖ"
    "ァィゥェォッャュョヮヵヶゝゞヽヾ〻"
)
# Backward-compatible alias used by older call sites / tests.
_NO_LINE_START = _LINE_START_KINSOKU

# JIS X 4051 行末禁則: a line must not end with these opening brackets.
_LINE_END_KINSOKU = set("「『（(［〔【｛{〈《‘“")

# ぶら下げ: these may hang into the right margin by one punctuation width.
_HANGING_PUNCT = set("、。，．,.,！!？?…")

# Break AFTER these when wrapping (punctuation and spaces).
_BREAK_AFTER = set("。．、，,！!？?：:；;〜～—–…・/／ 　")

# Longer bunsetsu / auxiliary endings; matched longest-first.
_BREAK_AFTER_WORDS = (
    "けれども",
    "について",
    "にとって",
    "に対して",
    "に関して",
    "ですから",
    "ですので",
    "ですけど",
    "ますけど",
    "ました",
    "でした",
    "ません",
    "ながら",
    "として",
    "という",
    "だから",
    "なので",
    "やすい",
    "にくい",
    "られる",
    "させる",
    "される",
    "くらい",
    "ぐらい",
    "ばかり",
    "ので",
    "のに",
    "から",
    "まで",
    "より",
    "など",
    "ほど",
    "たり",
    "だり",
    "たら",
    "だら",
    "ては",
    "ても",
    "でも",
    "って",
    "です",
    "ます",
    "だけ",
    "にも",
)

# Single-mora particles that typically end a bunsetsu. Sentence-final
# ね/よ/わ/さ stay with the preceding verb (見てね, しないよ).
_BREAK_AFTER_PARTICLES = set("はがをにへとでもやのか")

# ASS hard newline. Never use lowercase \n — some renderers show a stray "n".
ASS_NEWLINE = r"\N"

_DEFAULT_MAX_LINES = 3
_MIN_FONT_SIZE = 48
# Extra inset so outline/shadow never clip the left/right edges.
_WIDTH_SAFETY_PX = 16


def char_width(ch: str) -> float:
    """Rough monospaced-width estimate: CJK / fullwidth = 1, ASCII ≈ 0.6."""
    code = ord(ch)
    if ch in " 　":
        return 0.4
    # Halfwidth Katakana / ASCII / Latin-1
    if code < 0x1100 or 0xFF61 <= code <= 0xFF9F:
        return 0.62
    return 1.0


def _normalize_text(text: str) -> str:
    """Collapse whitespace but keep intended content; strip bogus \\n / \\N sequences."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Literal backslash + n/N from a bad wrap must not reach the renderer as a visible "n".
    text = text.replace("\\N", "\n").replace("\\n", "\n")
    lines = [ln.strip() for ln in text.split("\n")]
    parts = [p for p in lines if p]
    return " ".join(parts) if parts else ""


def usable_text_width_px(cfg: AppConfig, font_size: int | None = None) -> int:
    """Pixel width available for a subtitle line inside the frame."""
    size = int(font_size or cfg.font_size)
    outline = max(int(getattr(cfg, "outline", 0) or 0), 0)
    width = int(cfg.width) - int(cfg.margin_l) - int(cfg.margin_r) - 2 * outline - _WIDTH_SAFETY_PX
    # At least a few CJK characters must fit.
    return max(width, size * 4)


def max_line_width_chars(cfg: AppConfig, font_size: int | None = None) -> float:
    """How many fullwidth units fit on one line at the given size."""
    size = int(font_size or cfg.font_size)
    px = usable_text_width_px(cfg, size)
    # CJK glyphs in Noto / Yu Gothic are ~1em wide.
    fitted = px / max(size, 1)
    cap = float(getattr(cfg, "max_chars_per_line", 0) or 0)
    if cap > 0:
        # Config value is a cap, never allow it to exceed the pixel budget.
        return max(4.0, min(fitted, cap))
    return max(4.0, fitted)


def _try_font(path: Path, size: int, index: int):
    from PIL import ImageFont

    return ImageFont.truetype(str(path), size, index=index)


@lru_cache(maxsize=8)
def _font_face_index(font_path: str) -> int | None:
    path = Path(font_path)
    if not path.is_file():
        return None
    suffix = path.suffix.lower()
    max_idx = 8 if suffix in {".ttc", ".otc"} else 1
    for idx in range(max_idx):
        try:
            font = _try_font(path, 48, idx)
        except Exception:
            continue
        try:
            width = font.getlength("あ")
        except Exception:
            try:
                bbox = font.getbbox("あ")
                width = (bbox[2] - bbox[0]) if bbox else 0
            except Exception:
                width = 0
        if width >= 24:
            return idx
    return 0 if suffix in {".ttf", ".otf"} else None


def _load_measure_font(cfg: AppConfig, font_size: int):
    path = Path(getattr(cfg, "font_path", "") or "")
    idx = _font_face_index(str(path)) if path.is_file() else None
    if idx is None:
        return None
    try:
        return _try_font(path, font_size, idx)
    except Exception:
        return None


def measure_text_px(text: str, cfg: AppConfig, font_size: int | None = None) -> float:
    """Width of text in pixels; falls back to an em-based estimate."""
    size = int(font_size or cfg.font_size)
    if not text:
        return 0.0
    font = _load_measure_font(cfg, size)
    if font is not None:
        try:
            if hasattr(font, "getlength"):
                return float(font.getlength(text))
            bbox = font.getbbox(text)
            return float(bbox[2] - bbox[0]) if bbox else 0.0
        except Exception:
            pass
    return sum(char_width(ch) for ch in text) * size


def _char_kind(ch: str) -> str:
    """Coarse script class for typography-aware wrap decisions."""
    if ch in " 　":
        return "space"
    if ch in _LINE_START_KINSOKU or ch in _LINE_END_KINSOKU or ch in _BREAK_AFTER or ch in _HANGING_PUNCT:
        return "punct"
    code = ord(ch)
    # Katakana letters only (exclude ・ U+30FB and ー U+30FC, already punct).
    if 0x30A1 <= code <= 0x30FA or 0xFF66 <= code <= 0xFF9D:
        return "kata"
    if 0x3041 <= code <= 0x3096:
        return "hira"
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or ch == "々"
    ):
        return "kanji"
    if ch.isdigit() or ("０" <= ch <= "９"):
        return "digit"
    if ch.isascii() and (ch.isalnum() or ch in ".'-"):
        return "latin"
    return "other"


def _kinsoku_allows_break_after(text: str, i: int) -> bool:
    """True if a line break after text[i] would not violate JIS kinsoku."""
    if i < 0 or i >= len(text) - 1:
        return False
    ch = text[i]
    nxt = text[i + 1]
    if ch in _LINE_END_KINSOKU:
        return False
    if nxt in _LINE_START_KINSOKU:
        return False
    return True


def _can_break_after(text: str, i: int) -> bool:
    """Preferred typographic break after text[i] that also respects kinsoku."""
    if not _kinsoku_allows_break_after(text, i):
        return False
    return _break_score(text, i) >= 50



# Multi-char matches that are false friends when glued to the previous kana.
_MULTI_WORD_PREV_BLOCK = {
    "まで": set("ま"),  # ままで = まま + で, not まで
}

# Single-mora "particles" that are actually the start of a longer word.
_PARTICLE_FOLLOW_BLOCK = {
    "と": ("き", "ころ", "ても", "りあえず", "にかく"),  # とき / ところ / とても
    "や": ("すい", "さしい"),  # やすい / やさしい
    "で": ("きる", "きて", "きた", "す", "した"),  # できる / です
    "も": ("の", "っと"),  # もの / もっと
    "か": ("ら",),  # mid-から
    "に": ("ついて", "とって"),
}


def _multi_word_bound_ok(text: str, start: int, word: str) -> bool:
    if start > 0 and text[start - 1] in _MULTI_WORD_PREV_BLOCK.get(word, ()):
        return False
    return True


def _is_false_particle(text: str, i: int, ch: str) -> bool:
    rest = text[i + 1 :]
    return any(rest.startswith(suf) for suf in _PARTICLE_FOLLOW_BLOCK.get(ch, ()))


def _break_score(text: str, i: int) -> int:
    """Quality of a break after index i. -1 = illegal; higher is better."""
    if not _kinsoku_allows_break_after(text, i):
        return -1
    ch = text[i]
    nxt = text[i + 1]
    if ch in "。．！!？?":
        return 100
    if ch in "、，,":
        return 90
    if ch in " 　":
        return 85
    if ch in _BREAK_AFTER:
        return 80
    for word in _BREAK_AFTER_WORDS:
        n = len(word)
        start = i - n + 1
        if n and start >= 0 and text[start : i + 1] == word and _multi_word_bound_ok(text, start, word):
            return 70
    if ch in _BREAK_AFTER_PARTICLES and not _is_false_particle(text, i, ch):
        return 65
    kind = _char_kind(ch)
    nxt_kind = _char_kind(nxt)
    if kind in {"hira", "kata"} and nxt_kind == "kanji":
        return 55
    if kind == "kata" and nxt_kind == "hira":
        return 50
    if kind in {"digit", "latin"} and nxt_kind in {"kanji", "hira", "kata"}:
        return 50
    if kind == "kanji" and nxt_kind == "kanji":
        return 15
    if kind == "kanji" and nxt_kind == "hira":
        return 0  # okurigana: 見/て, 取/り
    if kind == "hira" and nxt_kind == "hira":
        return 8
    if kind == "kata" and nxt_kind == "kata":
        return 5
    if kind == nxt_kind and kind in {"digit", "latin"}:
        return 5
    return 20


def _sticky_group_start(text: str, end_idx: int) -> int:
    """Start index of the typographic unit containing end_idx.

    Keeps okurigana with their kanji (見てね, 取り入れやすい), keeps a
    katakana word together (コンパクト, ツイスト), and keeps digits/latin runs
    intact. Trailing kinsoku / hanging punctuation stay with the unit.
    """
    if not text or end_idx < 0:
        return 0
    j = min(end_idx, len(text) - 1)
    while j > 0 and text[j] in (_LINE_START_KINSOKU | _HANGING_PUNCT):
        j -= 1
    kind = _char_kind(text[j])
    i = j
    if kind == "hira":
        # Hiragana run plus preceding kanji + okurigana chains: 取り入れやすい.
        while i > 0:
            prev = text[i - 1]
            pk = _char_kind(prev)
            if pk == "hira" or prev in _LINE_START_KINSOKU:
                i -= 1
            elif pk == "kanji":
                i -= 1
            else:
                break
    elif kind == "kanji":
        while i > 0 and _char_kind(text[i - 1]) == "kanji":
            i -= 1
        # Number + counter / unit: 45度, 約45度, 左右約45度.
        if i > 0 and _char_kind(text[i - 1]) == "digit":
            while i > 0 and _char_kind(text[i - 1]) == "digit":
                i -= 1
            while i > 0 and _char_kind(text[i - 1]) == "kanji":
                i -= 1
    elif kind == "kata":
        while i > 0 and (_char_kind(text[i - 1]) == "kata" or text[i - 1] in _LINE_START_KINSOKU):
            i -= 1
    elif kind in {"latin", "digit"}:
        while i > 0 and _char_kind(text[i - 1]) == kind:
            i -= 1
        # Keep 約45度-style number phrases attached to adjacent kanji units
        # only when the overflow is inside the digits; kanji before digits
        # (約45) stays with the number if immediately adjacent.
        while i > 0 and _char_kind(text[i - 1]) == "kanji":
            i -= 1
    return i


def _hang_budget_px(text: str, width_of, max_width: float) -> float:
    """How many extra pixels a trailing hanging punct cluster may occupy."""
    i = len(text)
    while i > 0 and text[i - 1] in _HANGING_PUNCT:
        i -= 1
    if i == len(text) or i == 0:
        return 0.0
    return float(width_of(text[i:]))


def _is_hanging_overflow(text: str, width_of, max_width: float) -> bool:
    """True if text only exceeds the measure because of trailing ぶら下げ punct."""
    i = len(text)
    while i > 0 and text[i - 1] in _HANGING_PUNCT:
        i -= 1
    if i == len(text) or i == 0:
        return False
    body, hang = text[:i], text[i:]
    body_w = float(width_of(body))
    if body_w > max_width + 1e-6:
        return False
    total = float(width_of(text))
    budget = float(width_of(hang)) + 1.0
    return total <= max_width + budget + 1e-6


def _exceeds(text: str, width_of, max_width: float, *, allow_hang: bool = True) -> bool:
    if not text:
        return False
    if float(width_of(text)) <= max_width + 1e-6:
        return False
    if allow_hang and _is_hanging_overflow(text, width_of, max_width):
        return False
    return True


def _forced_kinsoku_break(text: str, max_left: int) -> int:
    """Length of the left part after 追い出し so kinsoku holds. 0 if impossible."""
    # Walk left from max_left, carrying characters onto the next line until
    # the split is legal (or we would leave an empty left part).
    n = min(max_left, len(text) - 1)
    while n >= 1:
        left, right = text[:n], text[n:]
        if left and right and _kinsoku_allows_break_after(text, n - 1):
            return n
        n -= 1
    return 0


def _find_break_len(text: str, width_of, max_width: float) -> int:
    """Return length of the left line when `text` does not fit as a whole.

    Prefers hanging punctuation already handled by the caller. Then prefers
    a nearby punctuation / bunsetsu break, then 追い出し of the last sticky
    word, then any kinsoku-legal split. Never returns a left part that
    starts the right part with 行頭禁則 or ends with 行末禁則 when avoidable.
    """
    n = len(text)
    if n <= 1:
        return n

    k = n
    while k > 0 and _exceeds(text[:k], width_of, max_width, allow_hang=True):
        k -= 1
    if k < 1:
        k = 1
    if k >= n:
        return n

    lookback = max(8, min(14, (k * 2) // 3))
    window_start = max(1, k - lookback)

    # 1) Prefer the rightmost clause punctuation (、。) when the left part
    # already fills a reasonable share of the line. This keeps captions on
    # 文節 boundaries instead of packing the next clause onto the same line.
    min_punct_fill = max_width * 0.35
    for i in range(k - 1, 0, -1):
        left = text[: i + 1]
        if _exceeds(left, width_of, max_width, allow_hang=True):
            continue
        if _break_score(text, i) >= 90 and float(width_of(left)) >= min_punct_fill - 1e-6:
            return i + 1

    # 2) Rightmost bunsetsu / particle break in a nearby window, then a
    # mere script-boundary (ツイスト/する) if no particle is available.
    for threshold in (65, 50):
        for i in range(k - 1, window_start - 1, -1):
            if _exceeds(text[: i + 1], width_of, max_width, allow_hang=True):
                continue
            if _break_score(text, i) >= threshold:
                return i + 1

    # 3) 追い出し: if the ragged edge sits inside a sticky word, push the
    # whole word to the next line (when the preceding part still fits).
    # The first overflowing character is text[k] when k < n.
    overflow_at = min(k, n - 1)
    grp = _sticky_group_start(text, overflow_at)
    if 2 <= grp <= k and not _exceeds(text[:grp], width_of, max_width, allow_hang=True):
        if _kinsoku_allows_break_after(text, grp - 1):
            return grp

    # 4) Rightmost kinsoku-legal break at or before the ragged edge.
    forced = _forced_kinsoku_break(text, k)
    if forced:
        return forced

    # 5) Still illegal (e.g. a long run of 行頭禁則): take one character if
    # possible, otherwise give up and let the caller hang / keep going.
    return max(1, min(k, n - 1))


def _wrap_by_width(text: str, width_of, max_width: float, max_lines: int) -> list[str]:
    """Greedy typographic wrap shared by pixel-accurate and em-estimate paths."""
    text = _normalize_text(text)
    if not text:
        return []
    limit = max(1, min(int(max_lines), 6))
    lines: list[str] = []
    current = ""

    def flush_overlong(buf: str) -> str:
        while buf and _exceeds(buf, width_of, max_width, allow_hang=True):
            cut = _find_break_len(buf, width_of, max_width)
            if cut <= 0 or cut >= len(buf):
                break
            left, buf = buf[:cut].strip(), buf[cut:].lstrip()
            if left:
                lines.append(left)
            else:
                break
        return buf

    for ch in text:
        trial = current + ch
        if current and _exceeds(trial, width_of, max_width, allow_hang=True):
            cut = _find_break_len(trial, width_of, max_width)
            if cut <= 0 or cut >= len(trial):
                # Could not split; keep as hanging / forced single block.
                current = trial
            else:
                left, rest = trial[:cut].strip(), trial[cut:].lstrip()
                if left:
                    lines.append(left)
                current = flush_overlong(rest)
        else:
            current = trial
    if current.strip():
        # Last line: if it is overlong (no further chars to trigger a split),
        # flush; otherwise just append.
        current = flush_overlong(current.strip())
        if current.strip():
            lines.append(current.strip())
    lines = [ln.strip() for ln in lines if ln.strip()]

    if len(lines) > limit:
        head, tail = lines[: limit - 1], "".join(lines[limit - 1 :])
        lines = head + [tail]

    return lines


def line_fits_width(text: str, cfg: AppConfig, font_size: int | None = None) -> bool:
    """True if a finished subtitle line is inside the pixel budget (hanging allowed)."""
    size = int(font_size or cfg.font_size)
    max_px = float(usable_text_width_px(cfg, size))
    return not _exceeds(text, lambda s: measure_text_px(s, cfg, size), max_px, allow_hang=True)


def wrap_lines(text: str, cfg: AppConfig, font_size: int | None = None, max_lines: int | None = None) -> list[str]:
    """Wrap CJK / Latin copy into at most max_lines, preferring punctuation breaks.

    Does not insert Latin letters. Japanese is wrapped by glyph width, not spaces.
    Obeys JIS X 4051 行頭禁則 / 行末禁則: hanging punctuation (ぶら下げ) is
    preferred when a clause mark would otherwise start the next line; otherwise
    the last character is carried over with the mark (追い出し).
    """
    size = int(font_size or cfg.font_size)
    max_px = float(usable_text_width_px(cfg, size))
    limit = int(max_lines or getattr(cfg, "max_lines", _DEFAULT_MAX_LINES) or _DEFAULT_MAX_LINES)
    return _wrap_by_width(text, lambda s: measure_text_px(s, cfg, size), max_px, limit)


def wrap_jp(text: str, max_width: float, cfg: AppConfig | None = None, font_size: int | None = None) -> str:
    """Back-compat wrapper: returns ASS-joined lines.

    `max_width` is in fullwidth units when no pixel-accurate config is given.
    """
    if cfg is not None:
        return ASS_NEWLINE.join(wrap_lines(text, cfg, font_size=font_size))
    text = _normalize_text(text)
    if not text:
        return ""
    lines = _wrap_by_width(
        text,
        lambda s: sum(char_width(ch) for ch in s),
        float(max_width),
        _DEFAULT_MAX_LINES,
    )
    return ASS_NEWLINE.join(ln for ln in lines if ln)


def pick_font_size_and_lines(cfg: AppConfig, text: str) -> tuple[int, list[str]]:
    """Shrink the font if needed so wrapped lines stay inside the frame."""
    base = int(cfg.font_size)
    min_size = min(base, int(getattr(cfg, "min_font_size", _MIN_FONT_SIZE) or _MIN_FONT_SIZE))
    max_lines = int(getattr(cfg, "max_lines", _DEFAULT_MAX_LINES) or _DEFAULT_MAX_LINES)
    chosen_size = base
    chosen: list[str] = []
    for size in range(base, min_size - 1, -4):
        lines = wrap_lines(text, cfg, font_size=size, max_lines=max_lines)
        if lines and all(line_fits_width(ln, cfg, size) for ln in lines):
            return size, lines
        chosen_size, chosen = size, lines
    if not chosen:
        chosen = wrap_lines(text, cfg, font_size=chosen_size, max_lines=max_lines) or (
            [_normalize_text(text)] if text else []
        )
    return chosen_size, chosen

def subtitle_block_height_px(cfg: AppConfig, font_size: int, n_lines: int) -> int:
    outline = max(int(getattr(cfg, "outline", 0) or 0), 0)
    shadow = max(int(getattr(cfg, "shadow", 0) or 0), 0)
    # libass default line height is about 1em; outline/shadow add a little.
    line_h = int(round(font_size * 1.15))
    return max(1, n_lines) * line_h + outline + shadow


def ass_timestamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _escape_ass_text(text: str) -> str:
    # Do not touch ASS \\N newlines — escape each visual line separately.
    return (
        text.replace("\\", "\\\\")
        .replace("{", "\\{")
        .replace("}", "\\}")
    )


def build_ass(cfg: AppConfig, script: Script | None = None, plan: MatchPlan | None = None) -> str:
    """Build an ASS document from a script or an already-timed match plan."""
    events: list[tuple[float, float, str]] = []
    t = 0.0
    if plan is not None:
        for seg in plan.segments:
            events.append((t, t + seg.duration_sec, seg.text))
            t += seg.duration_sec
    elif script is not None:
        for seg in script.segments:
            events.append((t, t + seg.duration_sec, seg.text))
            t += seg.duration_sec
    else:
        raise ValueError("build_ass requires script or plan")

    bold = -1 if cfg.bold else 0
    header = f"""[Script Info]
Title: {plan.script_id if plan else (script.id if script else "auto-mix-cut")}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {cfg.width}
PlayResY: {cfg.height}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{cfg.font_name},{cfg.font_size},{cfg.primary_color},&H000000FF,{cfg.outline_color},{cfg.back_color},{bold},0,0,0,100,100,0,0,1,{cfg.outline},{cfg.shadow},{cfg.alignment},{cfg.margin_l},{cfg.margin_r},{cfg.margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    body = []
    for start, end, text in events:
        font_size, lines = pick_font_size_and_lines(cfg, text)
        if not lines:
            continue
        # Escape each visual line, then re-join with a real ASS newline (\N).
        escaped = ASS_NEWLINE.join(_escape_ass_text(line) for line in lines)
        overrides: list[str] = []
        if font_size != int(cfg.font_size):
            overrides.append(f"\\fs{font_size}")
        # Shrink MarginV only if a multi-line block would run off the top of the frame.
        block_h = subtitle_block_height_px(cfg, font_size, len(lines))
        min_margin = 48
        margin_v = int(cfg.margin_v)
        if margin_v + block_h > int(cfg.height) - 16:
            margin_v = max(min_margin, int(cfg.height) - 16 - block_h)
        tag = f"{{{''.join(overrides)}}}" if overrides else ""
        # Per-event MarginL/R/V of 0 inherit the style; pass our possibly adjusted MarginV.
        ev_margin_v = margin_v if margin_v != int(cfg.margin_v) else 0
        body.append(
            f"Dialogue: 0,{ass_timestamp(start)},{ass_timestamp(end)},Default,,0,0,{ev_margin_v},,{tag}{escaped}"
        )
    return header + "\n".join(body) + "\n"


def write_ass(path: Path, cfg: AppConfig, script: Script | None = None, plan: MatchPlan | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_ass(cfg, script=script, plan=plan), encoding="utf-8")
    return path
