"""标签-语音融合决策。

感知系统每个窗口给出情绪标签与置信度，语音/文字对话还提供用户原话；
两者可能不一致，因此按置信度分档使用：

- confidence < low（默认 0.3）：语音主导，标签只作参考；
- low <= confidence <= high（默认 0.6）：标签与语音综合判断；
- confidence > high：标签主导，语音只在极端情况下覆盖。

安全底线（不依赖标签置信度）：
1. 用户原话命中危机表达（自伤/轻生等）→ 固定安全出口话术；
2. 用户原话高度消极（强烈痛苦/绝望/功能受损）→ 至少 mild 共情，
   即使标签置信度很高、标签为 Positive 也要覆盖；
3. 系统状态窗口本身达到 severe → 固定安全出口话术。

本模块只做规则判定，不调用模型；大模型只负责在判定结果约束下组织话术。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ..config import Settings
from ..schemas import Severity, TriggerEvent

TextLevel = Literal["crisis", "high_negative", "negative", "neutral", "positive"]

# 明确的危机表达：命中后不依赖标签置信度，直接固定安全出口。
_CRISIS_PATTERNS: tuple[str, ...] = (
    "自杀",
    "轻生",
    "自残",
    "伤害自己",
    "结束生命",
    "结束自己的生命",
    "不想活",
    "活不下去",
    "活着没意思",
    "活着没有意义",
    "想死",
    "去死",
    "死了算了",
    "想消失",
    "割腕",
    "跳楼",
    "吞药",
    "不想醒来",
)

# 否定表达：先剔除，避免"我不想死"被"想死"误判为危机。
_NEGATED_CRISIS: tuple[str, ...] = (
    "不想死",
    "不想自杀",
    "不想轻生",
    "没有自杀",
    "没有轻生",
    "没有想过自杀",
    "从没想过自杀",
    "从未想过自杀",
    "不会自杀",
    "不会伤害自己",
    "没有伤害自己",
    "不想伤害自己",
    "没想死",
    "没想过死",
    "不想结束生命",
    "不想自残",
)

# 强消极：绝望/失控/功能受损，单独出现即视为高度消极。
_SEVERE_NEGATIVE: tuple[str, ...] = (
    "绝望",
    "崩溃",
    "撑不下去",
    "受够了",
    "生不如死",
    "没有希望",
    "看不到希望",
    "什么都做不好",
    "一无是处",
    "折磨",
    "麻木",
    "喘不过气",
    "被抛弃",
    "无助",
    "讨厌自己",
    "恨自己",
    "觉得自己没用",
    "没有人理解",
    "没人理解",
)

# 一般压力表达：出现两个，或带强化词时，升级为高度消极。
_STRESS_NEGATIVE: tuple[str, ...] = (
    "痛苦",
    "好累",
    "很累",
    "太累",
    "心累",
    "想哭",
    "大哭",
    "失眠",
    "焦虑",
    "害怕",
    "恐惧",
    "压力好大",
    "压力很大",
    "压抑",
    "孤独",
    "烦躁",
    "烦死了",
    "委屈",
    "难受",
    "难过",
    "低落",
    "不开心",
    "紧张",
    "担心",
    "睡不着",
    "不想说话",
    "不想动",
    "提不起劲",
    "没精神",
    "失败",
    "烦",
)

_WEAK_NEGATIVE: tuple[str, ...] = (
    "累",
    "烦",
    "压力",
    "低落",
    "不开心",
    "紧张",
    "担心",
    "睡不着",
    "没精神",
)

_POSITIVE: tuple[str, ...] = (
    "好多了",
    "好一点",
    "好些了",
    "没事",
    "还好",
    "谢谢",
    "感谢",
    "开心",
    "高兴",
    "快乐",
    "放松",
    "舒服",
    "不错",
    "顺利",
    "有希望",
    "恢复了",
    "挺好的",
    "很好",
    "安心",
    "轻松",
    "平静",
    "满意",
    "加油",
)

# 先剔除否定形式的消极表达，避免"不累"命中"累"。
_NEGATED_NEGATIVE: tuple[str, ...] = (
    "不累",
    "不难受",
    "不痛苦",
    "不焦虑",
    "不害怕",
    "不烦",
    "不崩溃",
    "不绝望",
    "没压力",
    "没有压力",
    "不紧张",
    "不低落",
    "不压抑",
    "不孤独",
    "不失眠",
)

_INTENSIFIERS: tuple[str, ...] = (
    "非常",
    "特别",
    "极度",
    "太",
    "真的",
    "完全",
    "彻底",
    "一直",
    "总是",
    "每天",
    "受不了",
    "要命",
)


@dataclass(slots=True)
class TextAssessment:
    """用户原话的消极程度评估结果（规则版，可替换成分类器）。"""

    level: TextLevel
    score: int
    matches: tuple[str, ...] = ()


@dataclass(slots=True)
class FusionDecision:
    """融合后的决策：模式、是否干预、严重度、类型与可读原因。"""

    mode: str
    intervene: bool
    severity: Severity
    kind: str
    reason: str
    fixed_script: bool = False
    text_level: TextLevel = "neutral"
    label: str = "Neutral"
    confidence: float = 0.0


_MODE_ZH: dict[str, str] = {
    "speech_dominant": "语音主导",
    "label_dominant": "标签主导",
    "combined": "综合判断",
    "text_extreme": "语音极端覆盖",
    "text_crisis": "语音危机兜底",
    "label_severe": "标签高危",
    "high_load": "高负荷降速",
}


def assess_user_text(text: str) -> TextAssessment:
    """规则评估用户原话：crisis / high_negative / negative / neutral / positive。"""
    normalized = " ".join((text or "").split())
    if not normalized:
        return TextAssessment("neutral", 0)

    # 先移除否定形式，避免"我不想死"命中"想死"。
    scan = normalized
    for phrase in sorted(_NEGATED_CRISIS, key=len, reverse=True):
        scan = scan.replace(phrase, "")
    crisis_hits = [p for p in _CRISIS_PATTERNS if p in scan]
    if crisis_hits:
        return TextAssessment("crisis", 100, tuple(crisis_hits))

    scan = normalized
    for phrase in sorted(_NEGATED_NEGATIVE, key=len, reverse=True):
        scan = scan.replace(phrase, "")

    strong = [p for p in _SEVERE_NEGATIVE if p in scan]
    stress = [p for p in _STRESS_NEGATIVE if p in scan]
    weak = [p for p in _WEAK_NEGATIVE if p in scan]
    positive = [p for p in _POSITIVE if p in normalized]
    intensifier = any(p in scan for p in _INTENSIFIERS)
    score = len(strong) * 3 + len(stress) * 2 + len(weak)
    if intensifier and (strong or stress or weak):
        score += 1

    if positive and not (strong or stress or weak):
        return TextAssessment("positive", len(positive), tuple(positive))
    if strong:
        return TextAssessment("high_negative", score, tuple(strong + stress + weak))
    if len(set(stress)) >= 2 or (stress and intensifier):
        return TextAssessment("high_negative", score, tuple(stress + weak))
    if stress or weak:
        return TextAssessment("negative", score, tuple(stress + weak))
    return TextAssessment("neutral", 0)


def _reason(
    mode: str,
    label: str,
    confidence: float,
    text_level: str,
    note: str,
) -> str:
    zh = _MODE_ZH.get(mode, mode)
    return (
        f"【融合:{zh}】标签={label}（置信度 {confidence:.2f}）、"
        f"语音={text_level}；{note}"
    )


def decide_dialogue(
    *,
    label: str,
    confidence: float,
    text: TextAssessment,
    event: TriggerEvent,
    cfg: Settings,
) -> FusionDecision:
    """按置信度分档 + 极端覆盖，决定对话回复的干预方式。"""
    low = float(cfg.fusion_confidence_low)
    high = float(cfg.fusion_confidence_high)

    # 1) 用户原话命中危机表达：无论标签置信度多高，都走固定安全出口。
    if text.level == "crisis":
        return FusionDecision(
            mode="text_crisis",
            intervene=True,
            severity="severe",
            kind="negative_emotion",
            reason=_reason(
                "text_crisis",
                label,
                confidence,
                text.level,
                f"用户原话命中危机表达 {list(text.matches)}，启用固定安全出口话术",
            ),
            fixed_script=True,
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    # 2) 标签已达高危：固定安全出口，不让模型自由发挥。
    if event.severity == "severe":
        return FusionDecision(
            mode="label_severe",
            intervene=True,
            severity="severe",
            kind=event.kind,
            reason=_reason(
                "label_severe",
                label,
                confidence,
                text.level,
                "系统状态窗口达到 severe，启用固定安全出口话术",
            ),
            fixed_script=True,
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    # 3) 语音高度消极：即使标签置信度很高且为 Positive，也强制 mild 共情。
    if text.level == "high_negative":
        return FusionDecision(
            mode="text_extreme",
            intervene=True,
            severity="mild",
            kind="negative_emotion",
            reason=_reason(
                "text_extreme",
                label,
                confidence,
                text.level,
                "用户语音高度消极，按极端情况覆盖标签",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    # 4) 脑电负荷通道独立：情绪标签置信度不参与负荷判定。
    if event.kind == "high_load":
        return FusionDecision(
            mode="high_load",
            intervene=True,
            severity="mild",
            kind="high_load",
            reason=_reason(
                "high_load",
                label,
                confidence,
                text.level,
                "脑电负荷等级偏高，使用降速引导",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    # 5) 置信度分档。
    if confidence < low:
        mode = "speech_dominant"
        if text.level in ("negative", "high_negative"):
            return FusionDecision(
                mode=mode,
                intervene=True,
                severity="mild",
                kind="negative_emotion",
                reason=_reason(
                    mode,
                    label,
                    confidence,
                    text.level,
                    f"置信度低于 {low:.2f}，主要依据用户原话，触发 mild 共情",
                ),
                text_level=text.level,
                label=label,
                confidence=confidence,
            )
        return FusionDecision(
            mode=mode,
            intervene=False,
            severity="normal",
            kind="stable",
            reason=_reason(
                mode,
                label,
                confidence,
                text.level,
                f"置信度低于 {low:.2f}，标签不足为据，按用户原话回应",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    if confidence > high:
        mode = "label_dominant"
        if label == "Negative":
            return FusionDecision(
                mode=mode,
                intervene=True,
                severity="mild",
                kind="negative_emotion",
                reason=_reason(
                    mode,
                    label,
                    confidence,
                    text.level,
                    f"置信度高于 {high:.2f}，以标签为主，触发 mild 共情",
                ),
                text_level=text.level,
                label=label,
                confidence=confidence,
            )
        return FusionDecision(
            mode=mode,
            intervene=False,
            severity="normal",
            kind="stable",
            reason=_reason(
                mode,
                label,
                confidence,
                text.level,
                f"置信度高于 {high:.2f}，标签未指向负向，正常回应",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )

    # 6) 0.3 <= 置信度 <= 0.6：标签与语音综合判断。
    mode = "combined"
    label_negative = label == "Negative"
    text_negative = text.level in ("negative", "high_negative")
    if label_negative and text_negative:
        return FusionDecision(
            mode=mode,
            intervene=True,
            severity="mild",
            kind="combined",
            reason=_reason(
                mode,
                label,
                confidence,
                text.level,
                f"置信度位于 {low:.2f}~{high:.2f}，标签与语音均为负向，综合判断触发 mild 共情",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )
    if label_negative or text_negative:
        return FusionDecision(
            mode=mode,
            intervene=True,
            severity="mild",
            kind="negative_emotion",
            reason=_reason(
                mode,
                label,
                confidence,
                text.level,
                f"置信度位于 {low:.2f}~{high:.2f}，标签或语音任一侧为负向，综合判断触发 mild 共情",
            ),
            text_level=text.level,
            label=label,
            confidence=confidence,
        )
    return FusionDecision(
        mode=mode,
        intervene=False,
        severity="normal",
        kind="stable",
        reason=_reason(
            mode,
            label,
            confidence,
            text.level,
            f"置信度位于 {low:.2f}~{high:.2f}，两侧均无负向证据，正常回应",
        ),
        text_level=text.level,
        label=label,
        confidence=confidence,
    )
