from types import SimpleNamespace

import pytest

from config import TIER_CONFIG, resolve_tier_config, settings
from services.provisioning_service import build_talkar_stack_model_config


@pytest.mark.parametrize(
    "plan_key,expected_rate,expected_concurrency,expected_stack,expected_tier,expected_tts,expected_stt",
    [
        ("shuru", 500, 3, "swadeshi", "standard", "smallest", "sarvam"),
        ("tez", 700, 10, "swadeshi_pro", "pro", "smallest", "sarvam"),
        ("safar", 900, 5, "passport", "standard", "deepgram", "deepgram"),
        ("vishwa", 1200, 15, "passport_pro", "pro", "deepgram", "deepgram"),
    ],
)
def test_new_plans_tier_config_and_stack_building(
    monkeypatch,
    plan_key,
    expected_rate,
    expected_concurrency,
    expected_stack,
    expected_tier,
    expected_tts,
    expected_stt,
):
    monkeypatch.setattr(settings, "TALKAR_SARVAM_KEY", "sarvam-test-key")
    monkeypatch.setattr(settings, "TALKAR_SMALLEST_AI_KEY", "smallest-test-key")
    monkeypatch.setattr(settings, "TALKAR_DEEPGRAM_KEY", "deepgram-test-key")
    monkeypatch.setattr(settings, "TALKAR_OPENAI_KEY", "openai-test-key")

    cfg = TIER_CONFIG[plan_key]
    assert cfg["per_minute_rate_paise"] == expected_rate
    assert cfg["concurrent_call_limit"] == expected_concurrency
    assert cfg["talkar_stack"] == expected_stack

    model_cfg = build_talkar_stack_model_config(
        cfg["talkar_stack"],
        default_voice_id=cfg.get("default_voice_id"),
    )
    assert model_cfg["stack_tier"] == expected_tier
    pipeline = model_cfg["byok"]["pipeline"]
    assert pipeline["llm"]["provider"] == "sarvam"
    assert pipeline["llm"]["model"] == "sarvam-105b-conversations"
    assert pipeline["tts"]["provider"] == expected_tts
    assert pipeline["stt"]["provider"] == expected_stt
    assert pipeline["extraction_llm"]["provider"] == "openai"
    assert pipeline["extraction_llm"]["model"] == "gpt-4.1-mini"


def test_legacy_plans_remain_backwards_compatible():
    assert TIER_CONFIG["starter"]["per_minute_rate_paise"] == 600
    assert TIER_CONFIG["starter"]["legacy"] is True
    assert TIER_CONFIG["growth"]["per_minute_rate_paise"] == 600
    assert TIER_CONFIG["growth"]["legacy"] is True
    assert TIER_CONFIG["pro"]["per_minute_rate_paise"] == 1800
    assert TIER_CONFIG["pro"]["legacy"] is True
    assert "talkar_stack" not in TIER_CONFIG["starter"]
    assert "talkar_stack" not in TIER_CONFIG["growth"]
    assert "talkar_stack" not in TIER_CONFIG["pro"]


def test_custom_plan_with_and_without_talkar_stack(monkeypatch):
    monkeypatch.setattr(settings, "TALKAR_SARVAM_KEY", "sarvam-test-key")
    monkeypatch.setattr(settings, "TALKAR_SMALLEST_AI_KEY", "smallest-test-key")
    monkeypatch.setattr(settings, "TALKAR_OPENAI_KEY", "openai-test-key")

    custom_with_stack = SimpleNamespace(
        plan="custom",
        per_minute_rate_paise=850,
        custom_config={
            "concurrent_call_limit": 20,
            "talkar_stack": "swadeshi_pro",
            "tts_provider": "smallest_ai",
        },
    )
    resolved_with = resolve_tier_config(custom_with_stack)
    assert resolved_with["talkar_stack"] == "swadeshi_pro"
    assert resolved_with["per_minute_rate_paise"] == 850

    model_cfg = build_talkar_stack_model_config(resolved_with["talkar_stack"])
    assert model_cfg["stack_tier"] == "pro"

    custom_without_stack = SimpleNamespace(
        plan="custom",
        per_minute_rate_paise=1500,
        custom_config={
            "concurrent_call_limit": 8,
            "tts_provider": "elevenlabs",
        },
    )
    resolved_without = resolve_tier_config(custom_without_stack)
    assert resolved_without.get("talkar_stack") is None


def test_build_talkar_stack_raises_on_missing_required_key(monkeypatch):
    monkeypatch.setattr(settings, "TALKAR_SARVAM_KEY", "")
    monkeypatch.setattr(settings, "TALKAR_OPENAI_KEY", "openai-test-key")
    with pytest.raises(ValueError, match="TALKAR_SARVAM_KEY"):
        build_talkar_stack_model_config("swadeshi")
