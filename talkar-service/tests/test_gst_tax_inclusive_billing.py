from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import HTTPException

from services.invoice_service import compute_tax_inclusive_breakdown
from routers.billing import (
    _resolve_tax_profile,
    _extract_credits_and_tax,
    create_topup_order,
    TopupRequest,
)


def test_inclusive_intra_state_10k():
    res = compute_tax_inclusive_breakdown(1000000, buyer_state_code="20", is_sez=False)
    assert res["gross_payable_paise"] == 1000000
    assert res["base_credits_paise"] == 847458
    assert res["tax_paise"] == 152542
    assert res["tax_type"] == "CGST+SGST"
    assert res["cgst_paise"] == 76271
    assert res["sgst_paise"] == 76271
    assert res["igst_paise"] == 0
    assert res["base_credits_paise"] + res["tax_paise"] == res["gross_payable_paise"]


def test_inclusive_inter_state_10k():
    res = compute_tax_inclusive_breakdown(1000000, buyer_state_code="27", is_sez=False)
    assert res["gross_payable_paise"] == 1000000
    assert res["base_credits_paise"] == 847458
    assert res["tax_paise"] == 152542
    assert res["tax_type"] == "IGST"
    assert res["cgst_paise"] == 0
    assert res["sgst_paise"] == 0
    assert res["igst_paise"] == 152542


def test_inclusive_odd_paisa_reconciliation():
    for gross in (50000, 50001, 99999, 100003, 1234567):
        res = compute_tax_inclusive_breakdown(gross, buyer_state_code="20", is_sez=False)
        assert res["base_credits_paise"] + res["tax_paise"] == gross
        assert res["cgst_paise"] + res["sgst_paise"] == res["tax_paise"]


def test_inclusive_sez_zero_tax():
    res = compute_tax_inclusive_breakdown(1000000, buyer_state_code="27", is_sez=True)
    assert res["gross_payable_paise"] == 1000000
    assert res["base_credits_paise"] == 1000000
    assert res["tax_paise"] == 0
    assert res["tax_type"] == "ZERO_RATED_SEZ"


def test_backwards_compat_legacy_notes_and_mid_payment_sez_isolation():
    customer = SimpleNamespace(onboarding_form={"is_sez": True, "state_code": "20"})
    notes_legacy = {
        "base_credits_paise": "1000000",
        "tax_paise": "180000",
        "is_sez": "false",
    }
    _, state_code, is_sez = _resolve_tax_profile(notes_legacy, customer)
    assert is_sez is False
    base, tax = _extract_credits_and_tax(notes_legacy, 1180000, state_code, is_sez)
    assert (base, tax) == (1000000, 180000)


def test_suborg_resolves_master_gstin_and_state():
    sub = SimpleNamespace(onboarding_form={})
    master = SimpleNamespace(onboarding_form={"gstin": "27AABCU9603R1ZM", "is_sez": False})
    gstin, state, is_sez = _resolve_tax_profile({}, sub, master)
    assert gstin == "27AABCU9603R1ZM"
    assert state == "27"
    assert is_sez is False


def _make_mock_db(customer, sub=None):
    db = AsyncMock()
    cust_res = MagicMock()
    cust_res.scalar_one_or_none.return_value = customer
    sub_res = MagicMock()
    sub_res.scalar_one_or_none.return_value = sub
    db.execute = AsyncMock(side_effect=[cust_res, sub_res])
    return db


@pytest.mark.asyncio
async def test_create_topup_order_tax_inclusive_10k():
    customer = SimpleNamespace(
        id=1,
        status="active",
        billing_org_id=None,
        onboarding_form={"state_code": "20", "is_sez": False},
    )
    sub = SimpleNamespace(tier="starter", custom_config=None)
    db = _make_mock_db(customer, sub)
    rzp_mock = AsyncMock(return_value={"id": "order_inc_10k"})

    with patch("routers.billing.razorpay_client.create_topup_order", rzp_mock):
        resp = await create_topup_order(
            TopupRequest(dograh_org_id=10, amount_rupees=10000),
            db=db,
        )

    assert resp["gross_payable_paise"] == 1000000
    assert resp["amount_paise"] == 1000000
    assert resp["base_credits_paise"] == 847458
    assert resp["tax_paise"] == 152542
    assert resp["tax_mode"] == "inclusive"
    assert rzp_mock.call_args.kwargs["amount_paise"] == 1000000
    assert rzp_mock.call_args.kwargs["extra_notes"]["tax_mode"] == "inclusive"


@pytest.mark.asyncio
async def test_create_topup_order_pending_deposit_rejects_under_net_activation_min():
    customer = SimpleNamespace(
        id=2,
        status="pending_deposit",
        billing_org_id=None,
        onboarding_form={"state_code": "20", "is_sez": False},
    )
    sub = SimpleNamespace(tier="starter", custom_config=None)  # 600,000 paise = ₹6,000 net min
    db = _make_mock_db(customer, sub)

    with pytest.raises(HTTPException) as exc:
        await create_topup_order(
            TopupRequest(dograh_org_id=11, amount_rupees=6000),
            db=db,
        )
    assert exc.value.status_code == 400
    assert "7080" in exc.value.detail
