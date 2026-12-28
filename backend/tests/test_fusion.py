"""标签-语音融合策略测试。"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.decision.empathizer import Empathizer
from app.decision.fusion import assess_user_text, decide_dialogue
from app.decision.prompt import build_reply_messages
from app.decision.validator import SAFE_REFERRAL_SPEECH
from app.providers.llm.base import LlmProvider
from app.schemas import Emotion, StateFrame, TriggerEvent, WindowStats


def make_event(kind: str = "stable", severity: str = "normal") -> TriggerEvent:
    return TriggerEvent(
        session_id="s-fusion",
        kind=kind,
        severity=severity,
        reason="测试事件",
        stats=WindowStats(
            window_size=4,
            negative_ratio=0.5,
            avg_confidence=0.8,
            negative_confidence=0.8,
        ),
    )


def decide(label: str, confidence: float, text: str, event: TriggerEvent | None = None):
    return decide_dialogue(
        label=label,
        confidence=confidence,
        text=assess_user_text(text),
        event=event or make_event(),
        cfg=Settings(fusion_confidence_low=0.3, fusion_confidence_high=0.6),
    )


def test_crisis_text_is_assessed_as_crisis() -> None:
    assert assess_user_text("我不想活了").level == "crisis"
    assert assess_user_text("我想结束自己的生命").level == "crisis"


def test_negated_crisis_is_not_crisis() -> None:
    assert assess_user_text("我不想死，只是最近很累").level != "crisis"
    assert assess_user_text("我没有自杀的想法").level != "crisis"


def test_high_negative_text_is_detected() -> None:
    assert assess_user_text("我真的撑不下去了，感觉很绝望，什么都做不好").level == "high_negative"


def test_positive_text_is_detected() -> None:
    assert assess_user_text("我今天好多了，谢谢你").level == "positive"


def test_low_confidence_uses_speech() -> None:
    d = decide("Negative", 0.2, "我今天有点累")
    assert d.mode == "speech_dominant"
    assert d.intervene
    assert d.severity == "mild"

    d2 = decide("Negative", 0.2, "我今天好多了，谢谢你")
    assert d2.mode == "speech_dominant"
    assert not d2.intervene
    assert d2.kind == "stable"


def test_high_confidence_uses_label() -> None:
    d = decide("Negative", 0.8, "我没事")
    assert d.mode == "label_dominant"
    assert d.intervene
    assert d.kind == "negative_emotion"

    d2 = decide("Positive", 0.8, "今天还行")
    assert d2.mode == "label_dominant"
    assert not d2.intervene


def test_extreme_speech_overrides_high_confidence_label() -> None:
    d = decide("Positive", 0.99, "我真的撑不下去了，感觉很绝望，什么都做不好")
    assert d.mode == "text_extreme"
    assert d.intervene
    assert d.severity == "mild"


def test_crisis_speech_overrides_high_confidence_label() -> None:
    d = decide("Positive", 0.99, "我不想活了")
    assert d.mode == "text_crisis"
    assert d.fixed_script
    assert d.severity == "severe"


def test_mid_confidence_combines_both() -> None:
    d = decide("Negative", 0.5, "我最近有点难受")
    assert d.mode == "combined"
    assert d.intervene
    assert d.kind == "combined"

    d2 = decide("Positive", 0.5, "我最近有点难受")
    assert d2.mode == "combined"
    assert d2.intervene
    assert d2.kind == "negative_emotion"

    d3 = decide("Positive", 0.5, "今天挺好的")
    assert d3.mode == "combined"
    assert not d3.intervene


@pytest.mark.parametrize("confidence", [0.3, 0.6])
def test_confidence_boundaries_are_combined(confidence: float) -> None:
    assert decide("Positive", confidence, "今天还行").mode == "combined"


def test_high_load_channel_is_independent_of_emotion_confidence() -> None:
    d = decide("Positive", 0.2, "我没事", make_event(kind="high_load", severity="mild"))
    assert d.mode == "high_load"
    assert d.kind == "high_load"
    assert d.intervene


def test_severe_event_uses_fixed_safety_exit() -> None:
    d = decide(
        "Negative",
        0.9,
        "我没事",
        make_event(kind="negative_emotion", severity="severe"),
    )
    assert d.mode == "label_severe"
    assert d.fixed_script
    assert d.severity == "severe"


class _ExplodingProvider(LlmProvider):
    name = "exploding"
    mode = "mock"

    async def complete(self, messages, *, temperature=0.7, max_tokens=256) -> str:
        raise AssertionError("危机话术不应调用大模型")


async def test_crisis_text_skips_llm_and_returns_fixed_script() -> None:
    provider = _ExplodingProvider()
    empathizer = Empathizer(provider, Settings(fusion_confidence_low=0.3, fusion_confidence_high=0.6))
    frame = StateFrame(
        session_id="s-fusion",
        emotion=Emotion(label="Positive", confidence=0.95),
        window="0.0s - 2.0s",
    )
    result = await empathizer.generate_reply(make_event(), "我不想活了", frame=frame)
    assert result.fusion_mode == "text_crisis"
    assert result.severity == "severe"
    assert result.provider == "rule"
    assert result.speech == SAFE_REFERRAL_SPEECH


def test_prompt_contains_fusion_guidance() -> None:
    messages = build_reply_messages(
        make_event(),
        "我没事",
        fusion_mode="speech_dominant",
        text_level="positive",
        label_confidence=0.2,
        label="Negative",
    )
    last_user = messages[-1]["content"]
    assert "融合决策" in last_user
    assert "语音主导" in last_user
    assert "不要仅凭标签下结论" in last_user


def test_combined_mild_fallback_is_not_crisis_hotline() -> None:
    from app.decision.validator import fallback_for

    result = fallback_for(make_event(kind="combined", severity="mild"))
    assert "12356" not in result.speech
    assert result.degraded is True
