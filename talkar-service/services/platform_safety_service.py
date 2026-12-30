"""Platform-Wide $1.00 Upstream Safety Shutdown & Maintenance Service."""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import PlatformSafetyEvent, PlatformSafetyState
from db.session import AsyncSessionLocal
from services import redis_client
from services.dograh_client import DograhSessionLocal, _has_dograh_db, _request_dograh_api
from services.notification_service import send_vendor_balance_alert

logger = logging.getLogger(__name__)

SAFETY_STATE_CACHE_KEY = "platform_safety:state"
SAFETY_STATE_CACHE_TTL = 300
VENDOR_OVERRIDE_KEY_PREFIX = "platform_safety:vendor_override:"
TRANSITION_LOCK_KEY = "platform_safety:transition_lock"
TRANSITION_LOCK_TTL = 15

DEFAULT_SAFETY_FLOOR_USD = 1.00
HYSTERESIS_RECOVERY_USD = 1.25
DEFAULT_USD_TO_INR = float(os.getenv("PLATFORM_SAFETY_USD_TO_INR", "85.0"))
ELEVENLABS_CHARS_PER_USD = float(os.getenv("PLATFORM_SAFETY_ELEVENLABS_CHARS_PER_USD", "5000.0"))
SMALLEST_CREDITS_PER_USD = float(os.getenv("PLATFORM_SAFETY_SMALLEST_CREDITS_PER_USD", "100.0"))
DEFAULT_CRITICAL_VENDORS = ("plivo", "deepgram", "smallest", "sarvam", "elevenlabs")


def _get_critical_vendors() -> set[str]:
    raw = os.getenv("SAFETY_CRITICAL_VENDORS", "").strip()
    if not raw:
        return set(DEFAULT_CRITICAL_VENDORS)
    return {v.strip().lower() for v in raw.split(",") if v.strip()}


def compute_vendor_remaining_usd(result: Any) -> float | None:
    """Normalize a VendorCheckResult to remaining prepaid USD equivalent.

    Returns ``None`` when the vendor should NOT participate in automatic
    ``< $1.00`` balance shutdowns (e.g. ``not_configured``, ``payg_active``,
    ``auto_recharge=True``, ``overages_enabled=True``, transient ``error``,
    or OpenAI MTD spend).
    """
    vendor = str(getattr(result, "vendor", "")).lower()
    status = str(getattr(result, "status", "")).lower()
    balance = getattr(result, "balance", None)
    units = str(getattr(result, "units", "") or "").upper()
    auto_recharge = bool(getattr(result, "auto_recharge", False))
    overages_enabled = bool(getattr(result, "overages_enabled", False))

    if status in ("not_configured", "payg_active", "error"):
        return None

    # OpenAI Admin API returns Month-To-Date SPEND, never remaining credit.
    if vendor == "openai":
        return None

    if vendor == "plivo":
        if auto_recharge or balance is None:
            return None
        bal = float(balance)
        return round(bal / DEFAULT_USD_TO_INR, 4) if units == "INR" else round(bal, 4)

    if vendor == "deepgram":
        if balance is None:
            return None
        return round(float(balance), 4)

    if vendor == "smallest":
        if balance is None:
            return None
        bal = float(balance)
        if units == "USD":
            return round(bal, 4)
        if units == "INR":
            return round(bal / DEFAULT_USD_TO_INR, 4)
        return round(bal / SMALLEST_CREDITS_PER_USD, 4)

    if vendor == "elevenlabs":
        if overages_enabled or balance is None:
            return None
        return round(float(balance) / ELEVENLABS_CHARS_PER_USD, 4)

    if vendor == "sarvam":
        # Confirmed 402 probe sets status="critical" and balance=0.0
        if status == "critical" and balance is not None and float(balance) == 0.0:
            return 0.0
        if balance is None:
            return None
        return round(float(balance) / DEFAULT_USD_TO_INR, 4)

    return None


def _serialize_state(row: PlatformSafetyState, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    expires_at = row.test_override_expires_at
    seconds_remaining = None
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        seconds_remaining = max(0, int((expires_at - now).total_seconds()))

    return {
        "is_shutdown": bool(row.is_shutdown),
        "mode": row.mode,
        "floor_usd": float(row.floor_usd or DEFAULT_SAFETY_FLOOR_USD),
        "triggered_by_vendor": row.triggered_by_vendor,
        "triggered_balance_usd": float(row.triggered_balance_usd) if row.triggered_balance_usd is not None else None,
        "breached_vendors": list(row.breached_vendors or []),
        "reason": row.reason,
        "auto_pause_campaigns": bool(row.auto_pause_campaigns),
        "block_new_calls": bool(row.block_new_calls),
        "test_override_vendor": row.test_override_vendor,
        "test_override_balance_usd": float(row.test_override_balance_usd) if row.test_override_balance_usd is not None else None,
        "test_override_expires_at": expires_at.isoformat() if expires_at else None,
        "test_override_seconds_remaining": seconds_remaining,
        "triggered_at": row.triggered_at.isoformat() if row.triggered_at else None,
        "triggered_by_admin": row.triggered_by_admin,
        "cleared_at": row.cleared_at.isoformat() if row.cleared_at else None,
        "cleared_by_admin": row.cleared_by_admin,
        "paused_campaign_ids": list(row.paused_campaign_ids or []),
        "updated_at": row.updated_at.isoformat() if row.updated_at else now.isoformat(),
    }


class PlatformSafetyService:
    """Manages platform-wide $1.00 safety shutdown, campaign draining, and test overrides."""

    async def _ensure_singleton(self, session: AsyncSession, lock: bool = False) -> PlatformSafetyState:
        stmt = select(PlatformSafetyState).where(PlatformSafetyState.id == 1)
        if lock:
            stmt = stmt.with_for_update()
        res = await session.execute(stmt)
        row = res.scalar_one_or_none()
        if row is None:
            row = PlatformSafetyState(id=1)
            session.add(row)
            await session.flush()
        return row

    async def _cache_state(self, state_dict: dict[str, Any]) -> None:
        redis_conn = await redis_client.get_redis()
        if not redis_conn:
            return
        try:
            await redis_conn.set(
                SAFETY_STATE_CACHE_KEY,
                json.dumps(state_dict, default=str),
                ex=SAFETY_STATE_CACHE_TTL,
            )
        except Exception as e:
            logger.debug(f"[PLATFORM SAFETY] Failed to cache state in Redis: {e}")

    async def get_active_overrides(self) -> dict[str, dict[str, Any]]:
        """Read active per-vendor $1 test overrides from Redis."""
        redis_conn = await redis_client.get_redis()
        if not redis_conn:
            return {}
        overrides: dict[str, dict[str, Any]] = {}
        for vendor in ("plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"):
            try:
                raw = await redis_conn.get(f"{VENDOR_OVERRIDE_KEY_PREFIX}{vendor}")
                if raw:
                    overrides[vendor] = json.loads(raw)
            except Exception:
                continue
        return overrides

    async def get_cached_or_db_state(self, db: AsyncSession | None = None) -> dict[str, Any]:
        """Fast pre-call state lookup (Redis -> Postgres fallback, enforcing lazy test expiry)."""
        now = datetime.now(timezone.utc)
        redis_conn = await redis_client.get_redis()
        if redis_conn:
            try:
                cached_raw = await redis_conn.get(SAFETY_STATE_CACHE_KEY)
                if cached_raw:
                    cached = json.loads(cached_raw)
                    exp_str = cached.get("test_override_expires_at")
                    if cached.get("mode") == "test_override" and exp_str:
                        exp_dt = datetime.fromisoformat(exp_str)
                        if exp_dt.tzinfo is None:
                            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                        if exp_dt <= now:
                            return await self.expire_test_override_if_needed()
                    return cached
            except Exception as e:
                logger.debug(f"[PLATFORM SAFETY] Redis read fallback to DB: {e}")

        if db is not None:
            row = await self._ensure_singleton(db, lock=False)
            if row.mode == "test_override" and row.test_override_expires_at:
                exp_dt = row.test_override_expires_at
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= now:
                    return await self.expire_test_override_if_needed()
            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)
            return state_dict

        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=False)
            if row.mode == "test_override" and row.test_override_expires_at:
                exp_dt = row.test_override_expires_at
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= now:
                    return await self.expire_test_override_if_needed()
            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)
            return state_dict

    async def expire_test_override_if_needed(self) -> dict[str, Any]:
        """Expire a timed-out test override and re-evaluate real vendors (EC-14 / EC-15)."""
        now = datetime.now(timezone.utc)
        should_resync = False
        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=True)
            if row.mode == "test_override" and row.test_override_expires_at:
                exp_dt = row.test_override_expires_at
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= now:
                    old_vendor = row.test_override_vendor
                    row.is_shutdown = False
                    row.mode = "normal"
                    row.block_new_calls = True
                    row.test_override_vendor = None
                    row.test_override_balance_usd = None
                    row.test_override_expires_at = None
                    row.triggered_by_vendor = None
                    row.triggered_balance_usd = None
                    row.breached_vendors = []
                    row.reason = None
                    row.cleared_at = now
                    row.cleared_by_admin = "system_ttl_expiry"
                    session.add(
                        PlatformSafetyEvent(
                            event_type="test_expired",
                            mode="normal",
                            triggered_by_vendor=old_vendor,
                            actor_email="system_ttl_expiry",
                            details={"expired_at": now.isoformat()},
                        )
                    )
                    await session.commit()
                    await session.refresh(row)
                    await self._cache_state(_serialize_state(row, now))
                    should_resync = True
            state_dict = _serialize_state(row, now)

        # Clean up Redis override keys
        redis_conn = await redis_client.get_redis()
        if redis_conn:
            for vendor in ("plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"):
                try:
                    await redis_conn.delete(f"{VENDOR_OVERRIDE_KEY_PREFIX}{vendor}")
                except Exception:
                    pass

        # EC-15: Re-evaluate real live vendor balances immediately so a real outage isn't cleared
        if should_resync:
            try:
                from services.vendor_balance_service import VendorBalanceService
                await VendorBalanceService().sync_all_vendors(force=True)
                state_dict = await self.get_cached_or_db_state()
            except Exception as e:
                logger.warning(f"[PLATFORM SAFETY] Post-expiry live resync failed: {e}")

        return state_dict

    async def evaluate_vendor_results(
        self,
        results: list[Any],
        *,
        notify_admins: bool = True,
    ) -> dict[str, Any]:
        """Evaluate live vendor results (+ any active overrides) against $1.00 floor."""
        now = datetime.now(timezone.utc)
        overrides = await self.get_active_overrides()
        critical_vendors = _get_critical_vendors()

        breached: list[dict[str, Any]] = []
        below_recovery: list[dict[str, Any]] = []

        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=True)
            floor_usd = float(row.floor_usd or DEFAULT_SAFETY_FLOOR_USD)
            recovery_usd = max(HYSTERESIS_RECOVERY_USD, floor_usd * 1.25)

            for res in results:
                vendor = str(getattr(res, "vendor", "")).lower()
                if vendor in overrides:
                    ov = overrides[vendor]
                    sim_usd = float(ov.get("balance_usd", 0.99))
                    if sim_usd < floor_usd:
                        breached.append(
                            {
                                "vendor": vendor,
                                "balance_usd": sim_usd,
                                "raw_balance": sim_usd,
                                "units": "USD",
                                "is_override": True,
                            }
                        )
                    continue

                if vendor not in critical_vendors:
                    continue

                rem_usd = compute_vendor_remaining_usd(res)
                if rem_usd is None:
                    continue

                entry = {
                    "vendor": vendor,
                    "balance_usd": rem_usd,
                    "raw_balance": getattr(res, "balance", None),
                    "units": getattr(res, "units", "USD"),
                    "is_override": False,
                }
                if rem_usd < floor_usd:
                    breached.append(entry)
                elif rem_usd < recovery_usd:
                    below_recovery.append(entry)

            # Respect manual maintenance mode without clobbering it
            if row.mode == "manual_maintenance" and row.is_shutdown:
                state_dict = _serialize_state(row, now)
                await self._cache_state(state_dict)
                return state_dict

            real_breached = [b for b in breached if not b.get("is_override")]

            if real_breached:
                primary = real_breached[0]
                was_shutdown = bool(row.is_shutdown)
                row.is_shutdown = True
                row.mode = "auto_low_balance"
                row.block_new_calls = True
                row.auto_pause_campaigns = True
                row.triggered_by_vendor = primary["vendor"]
                row.triggered_balance_usd = primary["balance_usd"]
                row.breached_vendors = real_breached
                row.reason = (
                    f"Automatic safety shutdown: {primary['vendor']} balance "
                    f"(${primary['balance_usd']:.2f} USD) fell below ${floor_usd:.2f} floor."
                )
                if not was_shutdown:
                    row.triggered_at = now
                    row.triggered_by_admin = "system_auto_guard"

                await session.commit()
                await session.refresh(row)
                state_dict = _serialize_state(row, now)
                await self._cache_state(state_dict)

                if not was_shutdown:
                    paused_ids = await self.pause_voice_agent_campaigns(
                        mode="auto_low_balance",
                        vendor=primary["vendor"],
                        reason=row.reason,
                    )
                    row.paused_campaign_ids = paused_ids
                    session.add(
                        PlatformSafetyEvent(
                            event_type="triggered",
                            mode="auto_low_balance",
                            triggered_by_vendor=primary["vendor"],
                            simulated_balance_usd=primary["balance_usd"],
                            actor_email="system_auto_guard",
                            affected_campaign_ids=paused_ids,
                            details={"breached_vendors": real_breached},
                        )
                    )
                    await session.commit()
                    await session.refresh(row)
                    state_dict = _serialize_state(row, now)
                    await self._cache_state(state_dict)

                    if notify_admins:
                        asyncio.create_task(
                            self._dispatch_safety_alert_nonblocking(
                                vendor=primary["vendor"],
                                balance_usd=primary["balance_usd"],
                                floor_usd=floor_usd,
                                paused_count=len(paused_ids),
                                tier="critical",
                            )
                        )
                return state_dict

            # No real vendor is below floor_usd
            if row.mode == "auto_low_balance" and row.is_shutdown:
                # Hysteresis check: only auto-recover if ALL critical vendors are >= $1.25
                if not below_recovery:
                    old_vendor = row.triggered_by_vendor
                    row.is_shutdown = False
                    row.mode = "normal"
                    row.triggered_by_vendor = None
                    row.triggered_balance_usd = None
                    row.breached_vendors = []
                    row.reason = None
                    row.cleared_at = now
                    row.cleared_by_admin = "system_auto_recovery"
                    session.add(
                        PlatformSafetyEvent(
                            event_type="cleared",
                            mode="normal",
                            triggered_by_vendor=old_vendor,
                            actor_email="system_auto_recovery",
                            details={"recovery_threshold_usd": recovery_usd},
                        )
                    )
                    await session.commit()
                    await session.refresh(row)
                    state_dict = _serialize_state(row, now)
                    await self._cache_state(state_dict)
                    return state_dict

            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)
            return state_dict

    async def start_test_override(
        self,
        *,
        vendor: str,
        simulated_balance_usd: float,
        ttl_minutes: int,
        pause_campaigns: bool,
        block_new_calls: bool,
        notify_admins: bool,
        admin_email: str,
    ) -> dict[str, Any]:
        """Activate a bounded-TTL $1.00 safety override test from talkar-admin."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=ttl_minutes)
        vendor = vendor.lower().strip()

        redis_conn = await redis_client.get_redis()
        if redis_conn:
            await redis_conn.set(
                f"{VENDOR_OVERRIDE_KEY_PREFIX}{vendor}",
                json.dumps(
                    {
                        "vendor": vendor,
                        "balance_usd": float(simulated_balance_usd),
                        "admin_email": admin_email,
                        "expires_at": expires_at.isoformat(),
                    }
                ),
                ex=ttl_minutes * 60,
            )

        paused_ids: list[int] = []
        reason = (
            f"TEST OVERRIDE: {vendor} simulated at ${simulated_balance_usd:.2f} "
            f"(below $1.00 floor) by {admin_email}"
        )

        if pause_campaigns:
            paused_ids = await self.pause_voice_agent_campaigns(
                mode="test_override",
                vendor=vendor,
                reason=reason,
            )

        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=True)
            row.is_shutdown = True
            row.mode = "test_override"
            row.triggered_by_vendor = vendor
            row.triggered_balance_usd = simulated_balance_usd
            row.breached_vendors = [
                {
                    "vendor": vendor,
                    "balance_usd": float(simulated_balance_usd),
                    "raw_balance": float(simulated_balance_usd),
                    "units": "USD",
                    "is_override": True,
                }
            ]
            row.reason = reason
            row.auto_pause_campaigns = pause_campaigns
            row.block_new_calls = block_new_calls
            row.test_override_vendor = vendor
            row.test_override_balance_usd = simulated_balance_usd
            row.test_override_expires_at = expires_at
            row.triggered_at = now
            row.triggered_by_admin = admin_email
            row.paused_campaign_ids = paused_ids
            session.add(
                PlatformSafetyEvent(
                    event_type="test_started",
                    mode="test_override",
                    triggered_by_vendor=vendor,
                    simulated_balance_usd=simulated_balance_usd,
                    actor_email=admin_email,
                    affected_campaign_ids=paused_ids,
                    details={
                        "ttl_minutes": ttl_minutes,
                        "pause_campaigns": pause_campaigns,
                        "block_new_calls": block_new_calls,
                    },
                )
            )
            await session.commit()
            await session.refresh(row)
            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)

        if notify_admins:
            asyncio.create_task(
                self._dispatch_safety_alert_nonblocking(
                    vendor=vendor,
                    balance_usd=simulated_balance_usd,
                    floor_usd=float(state_dict.get("floor_usd", 1.0)),
                    paused_count=len(paused_ids),
                    tier="critical",
                )
            )

        return state_dict

    async def clear_safety_shutdown(
        self,
        *,
        resume_paused_campaigns: bool,
        force_bypass: bool,
        admin_email: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Clear active test/manual/auto shutdown after verifying real vendor balances."""
        now = datetime.now(timezone.utc)
        redis_conn = await redis_client.get_redis()
        if redis_conn:
            for vendor in ("plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"):
                try:
                    await redis_conn.delete(f"{VENDOR_OVERRIDE_KEY_PREFIX}{vendor}")
                except Exception:
                    pass

        # Re-check real vendors before allowing clear unless force_bypass=True
        if not force_bypass:
            from types import SimpleNamespace
            from services.vendor_balance_service import VendorBalanceService
            summary = await VendorBalanceService().sync_all_vendors(force=True)
            vendors_data = summary.get("vendors", {})
            critical_vendors = _get_critical_vendors()
            floor_usd = DEFAULT_SAFETY_FLOOR_USD
            real_low = []
            for v_name, v_obj in vendors_data.items():
                if v_name not in critical_vendors:
                    continue
                rem_usd = compute_vendor_remaining_usd(SimpleNamespace(**v_obj))
                if rem_usd is not None and rem_usd < floor_usd:
                    real_low.append({"vendor": v_name, "balance_usd": round(rem_usd, 2)})
            if real_low:
                return False, {
                    "error": "real_vendor_below_floor",
                    "message": (
                        f"Cannot clear shutdown: real vendor(s) still below $1.00 floor: "
                        + ", ".join(f"{x['vendor']}=${x['balance_usd']:.2f}" for x in real_low)
                    ),
                    "breached_vendors": real_low,
                }

        paused_ids_to_resume: list[int] = []
        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=True)
            paused_ids_to_resume = list(row.paused_campaign_ids or [])
            old_mode = row.mode
            old_vendor = row.triggered_by_vendor

            row.is_shutdown = False
            row.mode = "normal"
            row.block_new_calls = True
            row.auto_pause_campaigns = True
            row.triggered_by_vendor = None
            row.triggered_balance_usd = None
            row.breached_vendors = []
            row.reason = None
            row.test_override_vendor = None
            row.test_override_balance_usd = None
            row.test_override_expires_at = None
            row.cleared_at = now
            row.cleared_by_admin = admin_email
            row.paused_campaign_ids = []
            session.add(
                PlatformSafetyEvent(
                    event_type="cleared",
                    mode="normal",
                    triggered_by_vendor=old_vendor,
                    actor_email=admin_email,
                    affected_campaign_ids=paused_ids_to_resume if resume_paused_campaigns else [],
                    details={"previous_mode": old_mode, "force_bypass": force_bypass},
                )
            )
            await session.commit()
            await session.refresh(row)
            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)

        resumed_ids: list[int] = []
        if resume_paused_campaigns and paused_ids_to_resume:
            resumed_ids = await self.resume_voice_agent_campaigns(paused_ids_to_resume)

        state_dict["resumed_campaign_ids"] = resumed_ids
        return True, state_dict

    async def set_manual_maintenance(
        self,
        *,
        enable: bool,
        reason: str,
        pause_campaigns: bool,
        admin_email: str,
    ) -> dict[str, Any]:
        """Toggle manual maintenance mode on or off."""
        if not enable:
            _, state_dict = await self.clear_safety_shutdown(
                resume_paused_campaigns=False,
                force_bypass=True,
                admin_email=admin_email,
            )
            return state_dict

        now = datetime.now(timezone.utc)
        paused_ids: list[int] = []
        if pause_campaigns:
            paused_ids = await self.pause_voice_agent_campaigns(
                mode="manual_maintenance",
                vendor="manual",
                reason=reason,
            )

        async with AsyncSessionLocal() as session:
            row = await self._ensure_singleton(session, lock=True)
            row.is_shutdown = True
            row.mode = "manual_maintenance"
            row.block_new_calls = True
            row.auto_pause_campaigns = pause_campaigns
            row.triggered_by_vendor = "manual"
            row.triggered_balance_usd = None
            row.reason = reason or f"Manual maintenance enabled by {admin_email}"
            row.triggered_at = now
            row.triggered_by_admin = admin_email
            row.paused_campaign_ids = paused_ids
            session.add(
                PlatformSafetyEvent(
                    event_type="triggered",
                    mode="manual_maintenance",
                    triggered_by_vendor="manual",
                    actor_email=admin_email,
                    affected_campaign_ids=paused_ids,
                    details={"reason": row.reason},
                )
            )
            await session.commit()
            await session.refresh(row)
            state_dict = _serialize_state(row, now)
            await self._cache_state(state_dict)
            return state_dict

    async def pause_voice_agent_campaigns(
        self,
        *,
        mode: str,
        vendor: str,
        reason: str,
    ) -> list[int]:
        """Pause all running/syncing campaigns on voice-agent (with DB fallback)."""
        paused_reason = "platform_safety_test" if mode == "test_override" else "platform_safety_shutdown"
        payload = {
            "paused_reason": paused_reason,
            "paused_vendor": vendor,
            "reason": reason,
        }

        for attempt in range(3):
            try:
                resp = await _request_dograh_api(
                    "POST",
                    "/api/v1/internal/platform-safety/pause-campaigns",
                    json=payload,
                    timeout=5.0,
                )
                if resp is not None and resp.status_code == 200:
                    data = resp.json()
                    return [int(cid) for cid in data.get("paused_campaign_ids", [])]
            except Exception as e:
                logger.warning(f"[PLATFORM SAFETY] voice-agent pause RPC attempt {attempt + 1} failed: {e}")
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))

        # EC-21 fallback: direct Dograh Postgres update if API is unreachable
        if _has_dograh_db():
            try:
                async with DograhSessionLocal() as dsession:
                    res = await dsession.execute(
                        text(
                            """
                            UPDATE campaigns
                            SET state = 'paused',
                                orchestrator_metadata = COALESCE(orchestrator_metadata, '{}'::jsonb)
                                    || jsonb_build_object(
                                        'paused_reason', :paused_reason,
                                        'paused_vendor', :paused_vendor,
                                        'paused_at', :paused_at
                                    )
                            WHERE state IN ('running', 'syncing')
                            RETURNING id
                            """
                        ),
                        {
                            "paused_reason": paused_reason,
                            "paused_vendor": vendor,
                            "paused_at": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    ids = [int(r) for r in res.scalars().all()]
                    await dsession.commit()
                    return ids
            except Exception as e:
                logger.error(f"[PLATFORM SAFETY] Direct Dograh DB pause fallback failed: {e}")
        return []

    async def resume_voice_agent_campaigns(self, campaign_ids: list[int]) -> list[int]:
        """Resume campaigns previously paused by platform safety shutdown."""
        if not campaign_ids:
            return []
        try:
            resp = await _request_dograh_api(
                "POST",
                "/api/v1/internal/platform-safety/resume-campaigns",
                json={"campaign_ids": campaign_ids},
                timeout=5.0,
            )
            if resp is not None and resp.status_code == 200:
                return [int(cid) for cid in resp.json().get("resumed_campaign_ids", [])]
        except Exception as e:
            logger.warning(f"[PLATFORM SAFETY] voice-agent resume RPC failed: {e}")
        return []

    async def get_voice_agent_live_counts(self) -> dict[str, int]:
        """Read-only count of running/syncing campaigns & active live calls."""
        try:
            resp = await _request_dograh_api(
                "GET",
                "/api/v1/internal/platform-safety/live-counts",
                timeout=3.0,
            )
            if resp is not None and resp.status_code == 200:
                data = resp.json()
                return {
                    "running_campaigns": int(data.get("running_campaigns", 0)),
                    "active_calls": int(data.get("active_calls", 0)),
                }
        except Exception:
            pass

        if _has_dograh_db():
            try:
                async with DograhSessionLocal() as dsession:
                    c_res = await dsession.execute(
                        text("SELECT COUNT(*) FROM campaigns WHERE state IN ('running', 'syncing')")
                    )
                    r_res = await dsession.execute(
                        text(
                            "SELECT COUNT(*) FROM workflow_runs "
                            "WHERE is_completed = FALSE "
                            "AND state IN ('running', 'initialized') "
                            "AND created_at >= NOW() - INTERVAL '2 hours'"
                        )
                    )
                    return {
                        "running_campaigns": int(c_res.scalar() or 0),
                        "active_calls": int(r_res.scalar() or 0),
                    }
            except Exception:
                pass
        return {"running_campaigns": 0, "active_calls": 0}

    async def _dispatch_safety_alert_nonblocking(
        self,
        *,
        vendor: str,
        balance_usd: float,
        floor_usd: float,
        paused_count: int,
        tier: str,
    ) -> None:
        try:
            await asyncio.wait_for(
                send_vendor_balance_alert(
                    vendor=vendor,
                    display_name=f"{vendor.upper()} (Platform Safety Shutdown — {paused_count} campaigns paused)",
                    tier=tier,
                    balance=balance_usd,
                    units="USD",
                    threshold=floor_usd,
                ),
                timeout=5.0,
            )
        except Exception as e:
            logger.warning(f"[PLATFORM SAFETY] Non-blocking admin alert failed: {e}")
