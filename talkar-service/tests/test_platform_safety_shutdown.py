"""Unit tests for Platform $1.00 Safety Shutdown & Vendor Normalization."""

from types import SimpleNamespace

from services.platform_safety_service import compute_vendor_remaining_usd


def _res(vendor, status="healthy", balance=10.0, units="USD", auto_recharge=False, overages_enabled=False):
    return SimpleNamespace(
        vendor=vendor,
        status=status,
        balance=balance,
        units=units,
        auto_recharge=auto_recharge,
        overages_enabled=overages_enabled,
    )


def test_openai_mtd_spend_never_triggers_floor():
    # Fresh month $0.00 MTD spend must NOT return 0.0 and shut down production
    assert compute_vendor_remaining_usd(_res("openai", "healthy", balance=0.0, units="USD")) is None
    assert compute_vendor_remaining_usd(_res("openai", "payg_active", balance=None, units="USD")) is None


def test_plivo_usd_and_inr_and_auto_recharge():
    assert compute_vendor_remaining_usd(_res("plivo", "critical", balance=0.85, units="USD")) == 0.85
    assert compute_vendor_remaining_usd(_res("plivo", "critical", balance=42.5, units="INR")) == 0.5
    assert compute_vendor_remaining_usd(_res("plivo", "healthy", balance=0.50, units="USD", auto_recharge=True)) is None


def test_deepgram_prepaid_vs_payg_and_error():
    assert compute_vendor_remaining_usd(_res("deepgram", "critical", balance=0.99, units="USD")) == 0.99
    assert compute_vendor_remaining_usd(_res("deepgram", "payg_active", balance=None, units="payg")) is None
    assert compute_vendor_remaining_usd(_res("deepgram", "error", balance=None, units="USD")) is None


def test_elevenlabs_overages_vs_prepaid_chars():
    assert compute_vendor_remaining_usd(_res("elevenlabs", "critical", balance=2500.0, units="characters")) == 0.5
    assert (
        compute_vendor_remaining_usd(
            _res("elevenlabs", "healthy", balance=100.0, units="characters", overages_enabled=True)
        )
        is None
    )


def test_smallest_and_sarvam_normalization():
    assert compute_vendor_remaining_usd(_res("smallest", "critical", balance=0.95, units="USD")) == 0.95
    assert compute_vendor_remaining_usd(_res("smallest", "critical", balance=50.0, units="credits")) == 0.5
    assert compute_vendor_remaining_usd(_res("sarvam", "healthy", balance=None, units="credits")) is None
    assert compute_vendor_remaining_usd(_res("sarvam", "critical", balance=0.0, units="credits")) == 0.0
