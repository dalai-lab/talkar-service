from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def health_check():
    maintenance_mode = False
    maintenance_reason = None
    try:
        from services.platform_safety_service import PlatformSafetyService
        state = await PlatformSafetyService().get_cached_or_db_state()
        if state.get("is_shutdown") and state.get("block_new_calls", True):
            maintenance_mode = True
            maintenance_reason = state.get("reason")
    except Exception:
        pass
    return {
        "status": "ok",
        "service": "talkar-service",
        "maintenance_mode": maintenance_mode,
        "maintenance_reason": maintenance_reason,
    }
