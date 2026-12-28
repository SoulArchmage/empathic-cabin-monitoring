"""Prompt 工程：把"情绪三分类 + 置信度 + 窗口（+ 脑电负荷等级）"翻译为结构化共情话术。

采用五段式结构（角色 / 约束 / 输入 / 输出模式 / 示例），并强制 JSON 输出，
便于下游做机器校验（见 validator.py）。用户消息里保留一行 [STATE] 机器可读摘要，
既给模型看，也让 Mock Provider 与日志审计都能拿到同一份上下文。

两路信号在主提示词里分工明确：情绪决定"陪伴还是 calming"，脑电负荷决定"要不要降速"。
"""

from __future__ import annotations

import json

from ..schemas import TriggerEvent, WindowStats

SYSTEM_PROMPT = """你是智能疏导仓内的心理安抚助手"小仓"。你的职责是情绪陪伴与放松引导。

【硬性约束】
1. 只做陪伴、共情与放松引导，绝不进行任何医学诊断或病理判断；
2. 禁止提及药物、处方、停药、偏方，禁止承诺疗效（如"保证你会好起来"）；
3. 话术不超过 60 个字，口语化、温和、可直接朗读；不要出现 Markdown、表情符号或列表；
4. 不使用"抑郁症""焦虑症""精神病"等临床名词来描述用户；
5. 无论用户状态如何，都必须保持尊重、不评判、不说教；
6. 若状态里给出脑电负荷偏高（high_load / 高 / 极高），优先给"降速、暂停、呼吸引导"这类
   立刻可执行的减负动作，不要追问原因、不要评价他的能力。

【输出格式】以 json 返回，且只返回一个对象，不要任何多余文字、不要代码块围栏：
{"speech": "话术", "strategy": "呼吸引导|共情复述|环境调节|轻量提问", "risk": "low|medium|high"}"""

_FEW_SHOT = [
    {
        "role": "user",
        "content": (
            '[STATE] {"kind": "negative_emotion", "severity": "mild", '
            '"emotion": "Negative", "confidence": 0.78, "negative_ratio": 0.5, '
            '"window": "55.0s - 57.0s", "duration_s": 4.0}\n'
            "请生成安抚话术。"
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"speech": "我注意到你好像有点低落，没关系，我在这儿陪着你。'
            '要不要先慢慢深吸一口气？", "strategy": "共情复述", "risk": "low"}'
        ),
    },
    {
        "role": "user",
        "content": (
            '[STATE] {"kind": "negative_emotion", "severity": "severe", '
            '"emotion": "Negative", "confidence": 0.91, "negative_ratio": 1.0, '
            '"window": "65.0s - 67.0s", "duration_s": 10.0}\n'
            "请生成安抚话术。"
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"speech": "你现在承受的东西有点多，我们先把节奏放慢。跟着我，'
            '吸气四秒，呼气六秒，我陪你一起。", "strategy": "呼吸引导", "risk": "medium"}'
        ),
    },
    {
        "role": "user",
        "content": (
            '[STATE] {"kind": "high_load", "severity": "mild", "emotion": "Neutral", '
            '"load_level": "High", "load_confidence": 0.91, '
            '"window": "65.0s - 67.0s", "duration_s": 4.0}\n'
            "请生成安抚话术。"
        ),
    },
    {
        "role": "assistant",
        "content": (
            '{"speech": "我注意到你已经连着忙了一阵，脑子有点吃紧了。先把手上这件事停一停，'
            '跟我慢慢呼气六秒，再继续。", "strategy": "呼吸引导", "risk": "low"}'
        ),
    },
]

_KIND_DESC = {
    "negative_emotion": "情绪识别在连续多个 2 秒窗口内判为 Negative（负向情绪）",
    "combined": "情绪标签与用户原话均指向负向（综合判断）",
    "high_load": "脑电监测显示认知负荷连续处于高/极高等级（任务过载、需要降速）",
    "recovered": "情绪已从负向回落至常态区间",
    "stable": "当前情绪平稳，没有持续负向",
}

_FUSION_DESC: dict[str, str] = {
    "speech_dominant": "语音主导（标签置信度低于下限）",
    "label_dominant": "标签主导（标签置信度高于上限）",
    "combined": "综合判断（标签置信度位于阈值区间）",
    "text_extreme": "语音极端覆盖（用户原话高度消极）",
    "high_load": "高负荷降速",
    "text_crisis": "语音危机兜底",
    "label_severe": "标签高危",
    "proactive": "主动干预（仅依据状态标签）",
    "recovered": "状态恢复收尾",
}

_FUSION_GUIDANCE: dict[str, str] = {
    "speech_dominant": "请以用户原话为主要依据；系统情绪标签置信度低，不要仅凭标签下结论。",
    "label_dominant": "请以系统情绪标签为主，但仍要承接用户原话；若两者冲突，用温和确认而不是生硬否定。",
    "combined": "请同时参考系统标签和用户原话；若两者都指向消极，要明确承接情绪并给出轻量建议。",
    "text_extreme": "用户原话表现出强烈消极情绪，即使标签平稳也必须认真回应：先承接痛苦，再给一个立刻可做的稳定动作。",
    "high_load": "优先给减负、暂停、呼吸引导，不追问原因、不评价能力。",
    "proactive": "请依据系统状态给出主动共情话术。",
    "recovered": "请给出简短、稳定的收尾确认。",
}


def _dominant(stats: WindowStats) -> str:
    ratios = {
        "Positive": stats.positive_ratio,
        "Neutral": stats.neutral_ratio,
        "Negative": stats.negative_ratio,
    }
    return max(ratios, key=ratios.get)


def state_digest(event: TriggerEvent) -> str:
    """机器可读的状态摘要，供模型、Mock Provider 与审计日志共用。"""
    stats = event.stats
    payload = {
        "kind": event.kind,
        "severity": event.severity,
        "emotion": _dominant(stats),
        "confidence": round(
            (stats.load_confidence if event.kind == "high_load" else stats.negative_confidence)
            or stats.avg_confidence,
            3,
        ),
        "negative_ratio": stats.negative_ratio if stats else 0.0,
        "window": stats.window if stats else "",
        "duration_s": stats.duration_s if stats else 0.0,
    }
    # 只有接入脑电负荷通道时才出现这两个键，未接入时摘要与旧版本逐字一致
    if stats is not None and stats.load_level:
        payload["load_level"] = stats.load_level
        payload["load_confidence"] = round(stats.load_confidence, 3)
        payload["load_high_ratio"] = round(stats.load_high_ratio, 3)
    return "[STATE] " + json.dumps(payload, ensure_ascii=False)


def build_messages(event: TriggerEvent, hint: str | None = None) -> list[dict[str, str]]:
    """构造 Chat Completions 风格的消息列表。"""
    lines = [
        state_digest(event),
        f"触发原因：{event.reason}",
        f"状态含义：{_KIND_DESC.get(event.kind, event.kind)}",
        f"严重程度：{event.severity}",
    ]
    if event.stats is not None and event.stats.load_level:
        lines.append(
            f"脑电负荷：{event.stats.load_level}（置信度 {event.stats.load_confidence:.2f}）"
        )
    if hint:
        lines.append(f"附加要求：{hint}")
    lines.append("请生成安抚话术。")
    return _compose(lines)


def build_reply_messages(
    event: TriggerEvent,
    user_text: str,
    hint: str | None = None,
    *,
    fusion_mode: str = "",
    text_level: str = "",
    label_confidence: float | None = None,
    label: str = "",
) -> list[dict[str, str]]:
    """构造语音对话回复的提示词：把用户原话 + 实时情绪状态 + 融合策略一起交给模型。"""
    lines = [
        state_digest(event),
        f"用户刚刚说：「{user_text}」",
        f"当前状态：{_KIND_DESC.get(event.kind, event.kind)}（严重度 {event.severity}）",
        (
            "请针对用户这句话做一句共情回应：先承接他的感受，"
            "再给一个轻量、立刻可做的建议，不要追问过多问题。"
        ),
    ]
    if fusion_mode:
        lines.append(f"融合决策：{_FUSION_DESC.get(fusion_mode, fusion_mode)}")
        if label_confidence is not None:
            lines.append(
                f"标签：{label or 'Unknown'}（置信度 {label_confidence:.2f}）；"
                f"语音：{text_level or 'neutral'}"
            )
        guidance = _FUSION_GUIDANCE.get(fusion_mode)
        if guidance:
            lines.append(guidance)
    if event.stats is not None and event.stats.load_level:
        lines.append(
            f"脑电负荷：{event.stats.load_level}（置信度 {event.stats.load_confidence:.2f}）"
        )
    if hint:
        lines.append(f"附加要求：{hint}")
    lines.append("请生成安抚话术。")
    return _compose(lines)


def _compose(lines: list[str]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        *_FEW_SHOT,
        {"role": "user", "content": "\n".join(lines)},
    ]


def prompt_digest(messages: list[dict[str, str]], limit: int = 280) -> str:
    """Prompt 摘要（脱敏 + 截断），随干预记录落库以便审计与答辩举证。"""
    flat = " | ".join(f"{m['role']}: {m['content']}" for m in messages)
    flat = " ".join(flat.split())
    return flat[:limit] + ("…" if len(flat) > limit else "")
