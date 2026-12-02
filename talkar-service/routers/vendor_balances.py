"""Router for Upstream Vendor Balance & Infrastructure Monitoring."""

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import TalkarAdmin, VendorAlertState
from db.session import get_db
from services.admin_auth import get_current_admin
from services.platform_safety_service import PlatformSafetyService
from services.vendor_balance_service import VendorBalanceService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/vendor-balances", tags=["Vendor Balances"])


class ThresholdUpdateRequest(BaseModel):
    vendor: str = Field(..., description="Provider name: plivo, deepgram, elevenlabs, smallest, openai, or sarvam")
    warning_threshold: float = Field(..., ge=0, description="Warning threshold level")
    critical_threshold: float = Field(..., ge=0, description="Critical threshold level")


@router.get("")
async def get_vendor_balances(
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Fetch the latest upstream vendor balances summary."""
    service = VendorBalanceService()
    return await service.get_latest_summary()


@router.post("/refresh")
async def refresh_vendor_balances(
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Force an immediate live poll against all upstream vendors."""
    service = VendorBalanceService()
    return await service.sync_all_vendors(force=True)


@router.put("/thresholds")
async def update_vendor_thresholds(
    request: ThresholdUpdateRequest,
    db: AsyncSession = Depends(get_db),
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Update custom warning and critical thresholds for a vendor."""
    vendor = request.vendor.lower().strip()
    if vendor not in ("plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"):
        raise HTTPException(status_code=400, detail="Invalid vendor name. Must be plivo, deepgram, elevenlabs, smallest, openai, or sarvam")

    state = await db.get(VendorAlertState, vendor)
    if not state:
        state = VendorAlertState(
            vendor=vendor,
            warning_threshold=request.warning_threshold,
            critical_threshold=request.critical_threshold,
        )
        db.add(state)
    else:
        state.warning_threshold = request.warning_threshold
        state.critical_threshold = request.critical_threshold

    await db.commit()
    await db.refresh(state)

    logger.info(
        f"[VENDOR THRESHOLDS] Admin {admin.email} updated {vendor} thresholds: "
        f"warning={state.warning_threshold}, critical={state.critical_threshold}"
    )

    return {
        "status": "success",
        "vendor": vendor,
        "warning_threshold": float(state.warning_threshold),
        "critical_threshold": float(state.critical_threshold),
    }


class SafetyOverrideTestRequest(BaseModel):
    vendor: Literal["plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"]
    simulated_balance_usd: float = Field(0.99, ge=0.0, le=5.0)
    ttl_minutes: int = Field(10, ge=1, le=60)
    pause_campaigns: bool = Field(True)
    block_new_calls: bool = Field(True)
    notify_admins: bool = Field(False)


class SafetyClearRequest(BaseModel):
    resume_paused_campaigns: bool = Field(False)
    force_bypass: bool = Field(False)


class MaintenanceToggleRequest(BaseModel):
    enable: bool
    reason: str = Field("Scheduled platform maintenance", max_length=500)
    pause_campaigns: bool = Field(True)


@router.get("/safety-status")
async def get_safety_status(
    db: AsyncSession = Depends(get_db),
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Return global $1.00 safety state + live voice-agent campaign/call counts."""
    svc = PlatformSafetyService()
    state = await svc.get_cached_or_db_state(db=db)
    counts = await svc.get_voice_agent_live_counts()
    return {
        **state,
        **counts,
    }


@router.post("/safety-test/override")
async def trigger_safety_test_override(
    request: SafetyOverrideTestRequest,
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Simulate a < $1.00 vendor balance for testing end-to-end safety shutdown."""
    svc = PlatformSafetyService()
    state = await svc.start_test_override(
        vendor=request.vendor,
        simulated_balance_usd=request.simulated_balance_usd,
        ttl_minutes=request.ttl_minutes,
        pause_campaigns=request.pause_campaigns,
        block_new_calls=request.block_new_calls,
        notify_admins=request.notify_admins,
        admin_email=admin.email,
    )
    counts = await svc.get_voice_agent_live_counts()
    return {
        **state,
        **counts,
        "paused_campaigns_count": len(state.get("paused_campaign_ids", [])),
    }


@router.post("/safety-test/clear")
@router.post("/safety-shutdown/clear")
async def clear_safety_test_or_shutdown(
    request: SafetyClearRequest,
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Clear active test override / safety shutdown after re-verifying real vendors."""
    svc = PlatformSafetyService()
    ok, result = await svc.clear_safety_shutdown(
        resume_paused_campaigns=request.resume_paused_campaigns,
        force_bypass=request.force_bypass,
        admin_email=admin.email,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/maintenance")
async def toggle_manual_maintenance(
    request: MaintenanceToggleRequest,
    admin: TalkarAdmin = Depends(get_current_admin),
) -> dict[str, Any]:
    """Enable or disable manual platform maintenance mode."""
    svc = PlatformSafetyService()
    return await svc.set_manual_maintenance(
        enable=request.enable,
        reason=request.reason,
        pause_campaigns=request.pause_campaigns,
        admin_email=admin.email,
    )
