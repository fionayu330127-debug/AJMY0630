"""Generate distinct Chinese short-video copy variants from a source text.

Works offline with structured templates. When an LLM API key is present,
the OpenAI-compatible hook is tried first and failures fall back to templates.
"""

from __future__ import annotations

import json
import random
import re
from typing import Any

from auto_cut.config import AppConfig
from auto_cut.models import Script, ScriptSegment
from auto_cut.validation import ValidationError

_SENT_SPLIT = re.compile(r"(?<=[。！？!?;；\n])\s*")
_CLAUSE_SPLIT = re.compile(r"(?<=[，,、])\s*")


def _clean(text: str) -> str:
    text = (text or "").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _strip_end(text: str) -> str:
    return re.sub(r"[。．！!？?，,、；;\s…]+$", "", (text or "").strip())


def _ensure_period(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return text
    if text[-1] not in "。！？!?;；":
        return text + "。"
    return text


def split_sentences(text: str) -> list[str]:
    parts = [_clean(p) for p in _SENT_SPLIT.split(_clean(text)) if _clean(p)]
    return parts or ([_clean(text)] if _clean(text) else [])


def extract_clauses(text: str) -> list[str]:
    sents = split_sentences(text)
    clauses: list[str] = []
    for sent in sents:
        bits = [_strip_end(b) for b in _CLAUSE_SPLIT.split(sent) if _strip_end(b)]
        if bits:
            clauses.extend(bits)
        else:
            clauses.append(_strip_end(sent))
    return clauses


def parse_requirements(requirements: str) -> dict[str, str]:
    """Best-effort parse of free-form 文案要求 into selling points / audience / tone / compliance."""
    raw = _clean(requirements)
    out = {"selling_points": "", "audience": "", "tone": "", "compliance": "", "raw": raw}
    if not raw:
        return out
    patterns = {
        "selling_points": r"(?:卖点|卖点是|突出|核心卖点|利益点)[:：]?\s*([^\n；;]+)",
        "audience": r"(?:人群|受众|对象|适合|目标人群)[:：]?\s*([^\n；;]+)",
        "tone": r"(?:语气|口吻|风格|调性)[:：]?\s*([^\n；;]+)",
        "compliance": r"(?:合规|禁忌|不要|避免|限制)[:：]?\s*([^\n；;]+)",
    }
    for key, pat in patterns.items():
        m = re.search(pat, raw)
        if m:
            out[key] = m.group(1).strip()
    return out


def _pick_clauses(clauses: list[str], n: int, rng: random.Random) -> list[str]:
    pool = list(clauses) if clauses else ["这款产品值得认真看一看"]
    if len(pool) >= n:
        # rotate but keep order diversity
        start = rng.randrange(len(pool))
        return [pool[(start + i) % len(pool)] for i in range(n)]
    out = list(pool)
    while len(out) < n:
        out.append(pool[len(out) % len(pool)])
    return out


def _audience_bit(req: dict[str, str], rng: random.Random) -> str:
    if req.get("audience"):
        aud = _strip_end(req["audience"])
        options = [
            f"特别适合{aud}。",
            f"如果你是{aud}，可以重点看看。",
            f"给{aud}准备的选择。",
        ]
        return options[rng.randrange(len(options))]
    return ""


def _tone_cta(req: dict[str, str], rng: random.Random) -> str:
    tone = (req.get("tone") or "").lower()
    soft = any(k in tone for k in ("温和", "温柔", "理性", "克制", "专业", "安静"))
    if soft:
        choices = ["详情可以慢慢了解。", "需要的话再看看完整说明。", "感兴趣再接着了解就好。"]
    else:
        choices = [
            "想了解的话，可以直接看商品详情。",
            "喜欢就收藏，需要再下单也不迟。",
            "完整参数和颜色都在详情页。",
        ]
    return choices[rng.randrange(len(choices))]


def _weave_points(req: dict[str, str], base: list[str]) -> list[str]:
    extra = req.get("selling_points")
    if extra:
        for part in re.split(r"[，,、/；;]+", extra):
            part = _strip_end(part)
            if part and part not in base:
                base.append(part)
    return base


# Each factory returns a complete short-video copy (2–4 short sentences).
def _angle_benefit_first(core, pts, req, rng):
    a, b, c = pts[0], pts[1], pts[2]
    aud = _audience_bit(req, rng)
    return f"先说重点：{_ensure_period(_strip_end(a))}{_ensure_period(_strip_end(b))}{aud}{_ensure_period(_strip_end(c))}{_tone_cta(req, rng)}"


def _angle_problem(core, pts, req, rng):
    a, b, c = pts[0], pts[1], pts[2]
    hooks = [
        "还在为这个小问题反复纠结吗？",
        "平时用起来不顺手，多半是没选对。",
        "同类产品看花了眼的话，先看这三点。",
    ]
    return f"{hooks[rng.randrange(len(hooks))]}{_ensure_period(_strip_end(a))}{_ensure_period(_strip_end(b) + '，使用起来更省心')}{req_or_empty(req)}{_tone_cta(req, rng)}"


def _angle_question(core, pts, req, rng):
    a, b = pts[0], pts[1]
    q = [
        f"为什么很多人开始关注「{_strip_end(a)}」？",
        f"你更在意的是{_strip_end(a)}，还是日常好不好用？",
        "同样的预算，怎样选才更不容易后悔？",
    ]
    return f"{q[rng.randrange(len(q))]}{_ensure_period(_strip_end(b))}{_ensure_period(_strip_end(pts[2]))}{_audience_bit(req, rng)}{_tone_cta(req, rng)}"


def _angle_demo(core, pts, req, rng):
    a, b, c = pts[0], pts[1], pts[2]
    return (
        f"实际用起来是这样的：{_ensure_period(_strip_end(a))}"
        f"{_ensure_period('操作简单，' + _strip_end(b))}"
        f"{_ensure_period(_strip_end(c))}"
        f"{_audience_bit(req, rng)}{_tone_cta(req, rng)}"
    )


def _angle_contrast(core, pts, req, rng):
    a, b = pts[0], pts[1]
    return (
        f"以前总觉得同类产品不是太厚重，就是细节不到位。"
        f"{_ensure_period('而这款更强调' + _strip_end(a))}"
        f"{_ensure_period(_strip_end(b))}"
        f"{_ensure_period(_strip_end(pts[2]))}"
        f"{_tone_cta(req, rng)}"
    )


def _angle_lifestyle(core, pts, req, rng):
    a, b = pts[0], pts[1]
    return (
        f"放进日常里，才会知道它好不好用。"
        f"{_ensure_period(_strip_end(a))}"
        f"{_ensure_period(_strip_end(b))}"
        f"{_audience_bit(req, rng)}{_tone_cta(req, rng)}"
    )


def _angle_feature_stack(core, pts, req, rng):
    listed = "，".join(_strip_end(p) for p in pts[:3] if p)
    return (
        f"几个关键点放在一起看更清楚：{listed}。"
        f"{_audience_bit(req, rng)}{_tone_cta(req, rng)}"
    )


def _angle_social(core, pts, req, rng):
    a, b = pts[0], pts[1]
    return (
        f"身边人问得最多的，往往就是这几点。"
        f"{_ensure_period(_strip_end(a))}"
        f"{_ensure_period(_strip_end(b))}"
        f"{_ensure_period(_strip_end(pts[2]))}"
        f"{_tone_cta(req, rng)}"
    )


def _angle_time(core, pts, req, rng):
    a, b = pts[0], pts[1]
    return (
        f"不想花太多时间研究参数，可以直接看结论。"
        f"{_ensure_period(_strip_end(a))}"
        f"{_ensure_period(_strip_end(b))}"
        f"{_audience_bit(req, rng)}{_tone_cta(req, rng)}"
    )


def _angle_closing(core, pts, req, rng):
    a, b = pts[0], pts[1]
    return (
        f"{_ensure_period(_strip_end(core if len(core) < 40 else a))}"
        f"{_ensure_period(_strip_end(b))}"
        f"{_audience_bit(req, rng)}"
        f"如果正需要这一类产品，可以把详情再对比一下。"
    )


def req_or_empty(req: dict[str, str]) -> str:
    return ""


ANGLES = [
    _angle_benefit_first,
    _angle_problem,
    _angle_question,
    _angle_demo,
    _angle_contrast,
    _angle_lifestyle,
    _angle_feature_stack,
    _angle_social,
    _angle_time,
    _angle_closing,
]


def _apply_compliance(text: str, req: dict[str, str]) -> str:
    banned = req.get("compliance") or ""
    if not banned:
        # light default: avoid medical / absolute claims if we accidentally introduced them
        text = re.sub(r"百分百|绝对|立马见效|治愈|治疗", "更合适", text)
        return text
    # If user listed words to avoid, drop sentences containing them when possible
    words = [w.strip() for w in re.split(r"[，,、/；;]+", banned) if w.strip()]
    sents = split_sentences(text)
    kept = []
    for s in sents:
        if words and any(w in s and w not in ("不要", "避免") for w in words if len(w) >= 2):
            continue
        kept.append(s)
    return "".join(kept) if kept else text


def fission_copies_template(
    source: str,
    requirements: str = "",
    count: int = 3,
    seed: int | None = None,
) -> list[str]:
    source = _clean(source)
    if not source:
        raise ValidationError("请先输入原始文案。")
    if count < 1 or count > 10:
        raise ValidationError("裂变数量需在 1 到 10 条之间。")
    req = parse_requirements(requirements)
    clauses = _weave_points(req, extract_clauses(source))
    core = _strip_end(split_sentences(source)[0]) if split_sentences(source) else source
    rng = random.Random(seed if seed is not None else (hash(source) & 0xFFFFFFFF))
    # shuffle angle order but keep it stable for the same source+count+requirements
    order = list(range(len(ANGLES)))
    rng.shuffle(order)
    out: list[str] = []
    seen: set[str] = set()
    i = 0
    guard = 0
    while len(out) < count and guard < 40:
        guard += 1
        angle = ANGLES[order[i % len(order)]]
        pts = _pick_clauses(clauses, 3, random.Random(rng.random() + i))
        text = _clean(angle(core, pts, req, random.Random(rng.randint(1, 10_000_000))))
        text = _apply_compliance(text, req)
        text = re.sub(r"[，,]{2,}", "，", text)
        text = re.sub(r"[，,]+(?=[。！？])", "", text)
        text = re.sub(r"。{2,}", "。", text)
        text = re.sub(r"\s+", "", text) if not re.search(r"[A-Za-z]", text) else re.sub(r" {2,}", " ", text)
        # keep a readable punctuation spacing-free Chinese paragraph
        if text and text not in seen:
            seen.add(text)
            out.append(text)
        i += 1
    if len(out) < count:
        # last-resort unique suffixes by rearranging clauses
        for j in range(count - len(out)):
            pts = _pick_clauses(clauses, 3, random.Random(1000 + j))
            text = f"{_ensure_period(pts[0])}{_ensure_period(pts[1])}{_tone_cta(req, rng)}"
            if text not in seen:
                out.append(text)
                seen.add(text)
    return out[:count]


LLM_SYSTEM = """你是中文短视频带货文案编辑。请根据用户给出的原始文案和可选要求，写出多条彼此不同的中文口播/字幕文案。
要求：
- 只返回 JSON：{"copies":["...","..."]}
- 每条 2～4 句，口语自然，信息具体，可直接做竖屏字幕。
- 角度要明显不同（利益点先行、问题切入、使用演示、场景代入、对比、问答等）。
- 不编造原文没有的关键参数；不使用医疗疗效或绝对化承诺。
- 如有合规要求，必须遵守。
- 不要只用「别再纠结了」「闭眼入」这类空泛开头/结尾硬拼原文。"""


def _try_llm_fission(cfg: AppConfig, source: str, requirements: str, count: int) -> list[str] | None:
    api_key = (cfg.llm_api_key or "").strip()
    if not api_key:
        return None
    user = (
        f"原始文案：\n{source}\n\n"
        f"文案要求：{requirements or '（无额外要求）'}\n\n"
        f"请生成 {count} 条不同的中文短视频文案。"
    )
    payload = {
        "model": cfg.llm_model,
        "temperature": 0.85,
        "messages": [
            {"role": "system", "content": LLM_SYSTEM},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
    }
    url = cfg.llm_base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    try:
        import urllib.request

        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=cfg.llm_timeout_sec) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw["choices"][0]["message"]["content"]
        data = json.loads(content)
        copies = data.get("copies") or data.get("items") or []
        out = [_clean(str(x)) for x in copies if _clean(str(x))]
        return out[:count] or None
    except Exception as exc:  # noqa: BLE001
        print(f"警告: LLM 文案裂变失败，改用模板。原因：{exc}")
        return None


def fission_copies(
    cfg: AppConfig,
    source: str,
    requirements: str = "",
    count: int = 3,
    use_llm: bool | None = None,
) -> tuple[list[str], str]:
    """Return (copies, source_tag) where source_tag is 'llm' or 'template'."""
    source = _clean(source)
    if not source:
        raise ValidationError("请先输入原始文案。")
    if count < 1 or count > 10:
        raise ValidationError("裂变数量需在 1 到 10 条之间。")
    if use_llm is None:
        use_llm = bool(cfg.llm_enabled and cfg.llm_api_key) or bool((cfg.llm_api_key or "").strip())
    if use_llm:
        llm = _try_llm_fission(cfg, source, requirements, count)
        if llm:
            if len(llm) < count:
                extra = fission_copies_template(source, requirements, count - len(llm))
                for item in extra:
                    if item not in llm:
                        llm.append(item)
                    if len(llm) >= count:
                        break
            return llm[:count], "llm"
    return fission_copies_template(source, requirements, count), "template"


_ROLE_TAGS = {
    "hook": ["hook", "closeup", "product"],
    "benefit": ["feature", "closeup", "product"],
    "demo": ["demo", "lifestyle", "feature"],
    "cta": ["cta", "pack", "product"],
}

_DURATION_WEIGHTS = {
    1: [1.0],
    2: [0.40, 0.60],
    3: [0.28, 0.42, 0.30],
    4: [0.22, 0.26, 0.32, 0.20],
}



def _clause_joiner(text: str) -> str:
    """Join regrouped clauses with Japanese 、 when the source is Japanese."""
    if re.search(r"[\u3040-\u30ff]", text or ""):
        return "、"
    return "，"


def copy_to_script(
    text: str,
    script_id: str,
    duration_sec: float = 15.0,
    mood: str = "energetic",
    product_id: str = "mix",
    title: str = "",
) -> Script:
    text = _clean(text)
    if not text:
        raise ValidationError("文案不能为空。")
    sents = split_sentences(text)
    if len(sents) == 1:
        clauses = extract_clauses(text)
        if len(clauses) >= 3:
            # regroup clauses into up to 4 short lines
            chunk = max(1, len(clauses) // 3)
            sents = []
            for i in range(0, len(clauses), chunk):
                sents.append(_ensure_period(_clause_joiner(text).join(clauses[i : i + chunk])))
        elif len(clauses) == 2:
            sents = [_ensure_period(clauses[0]), _ensure_period(clauses[1])]
    if len(sents) > 4:
        head, mid, tail = sents[0], sents[1:-1], sents[-1]
        # keep hook, merge middle into benefit+demo, keep cta
        mid_a = mid[: max(1, len(mid) // 2)]
        mid_b = mid[max(1, len(mid) // 2) :] or mid_a
        sents = [head, "".join(mid_a), "".join(mid_b), tail]
    n = max(1, min(len(sents), 4))
    sents = sents[:n]
    roles = {
        1: ["benefit"],
        2: ["hook", "cta"],
        3: ["hook", "demo", "cta"],
        4: ["hook", "benefit", "demo", "cta"],
    }[n]
    weights = _DURATION_WEIGHTS[n]
    total = max(float(duration_sec), 3.0)
    segments = []
    acc = 0.0
    for i, (role, sent) in enumerate(zip(roles, sents)):
        if i == n - 1:
            dur = round(total - acc, 3)
        else:
            dur = round(total * weights[i], 3)
        acc += dur
        segments.append(
            ScriptSegment(
                role=role,
                text=sent,
                duration_sec=max(dur, 0.8),
                visual_tags=list(_ROLE_TAGS[role]),
            )
        )
    # renormalize in case of min-duration bump
    raw = sum(s.duration_sec for s in segments)
    if raw > 0 and abs(raw - total) > 0.05:
        scale = total / raw
        for s in segments:
            s.duration_sec = round(max(s.duration_sec * scale, 0.8), 3)
    return Script(
        id=script_id,
        product_id=product_id,
        title=title or script_id,
        mood=mood,
        language="zh",
        template_id="fission",
        target_duration_sec=round(sum(s.duration_sec for s in segments), 3),
        tags=[],
        segments=segments,
    )



_THEME_STOP = {
    "你", "您", "我", "的", "了", "是", "在", "和", "与", "或", "也", "就", "都", "很", "还",
    "这", "那", "个", "吗", "吧", "啊", "呢", "把", "被", "让", "给", "对", "从", "到",
    "です", "ます", "これ", "それ", "この", "その", "もの", "こと",
}


def infer_theme(text: str, requirements: str = "", fallback: str = "") -> str:
    """Pick a short editable theme label from copy / requirements (no LLM)."""
    req = parse_requirements(requirements or "")
    selling = _strip_end(req.get("selling_points") or "")
    if selling:
        part = re.split(r"[，,、/；;]+", selling)[0].strip()
        if part:
            return part[:12]
    blob = _clean(text or "")
    if not blob:
        return (fallback or "未命名主题")[:12]
    m = re.search(r"[぀-ヿ㐀-鿿]{2,8}", blob)
    if m:
        token = m.group(0)
        if token not in _THEME_STOP:
            return token
    compact = re.sub(r"[s　]+", "", blob)
    drop = "。．！!？?，,、；;：:…·—-~～" + '"' + "'" + "「」『』（）()[]【】"
    for ch in drop:
        compact = compact.replace(ch, "")
    return (compact[:8] or fallback or "未命名主题")


def infer_mood(text: str, requirements: str = "") -> str:
    blob = (text or "") + " " + (requirements or "")
    mapping = [
        ("燃", "determined"),
        ("激昂", "energetic"),
        ("活力", "energetic"),
        ("欢快", "cheerful"),
        ("轻松", "playful"),
        ("可爱", "playful"),
        ("清新", "fresh"),
        ("温馨", "warm"),
        ("温暖", "warm"),
        ("舒缓", "calm"),
        ("安静", "calm"),
        ("专业", "determined"),
    ]
    for key, mood in mapping:
        if key in blob:
            return mood
    return "energetic"
