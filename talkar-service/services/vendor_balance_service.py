"""Upstream Vendor Balance & Credit Monitoring Service for Talkar Infrastructure.

Monitors Plivo, Deepgram, ElevenLabs, and Smallest AI. Enforces 10% alert hysteresis,
cooldown suppression, and Redis distributed lock synchronization.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import httpx
from pydantic import BaseModel
from sqlalchemy import desc, select, update

from config import settings
from db.models import VendorAlertState, VendorBalanceSnapshot
from db.session import AsyncSessionLocal
from services import redis_client
from services.notification_service import send_vendor_balance_alert

logger = logging.getLogger(__name__)

# Constants
SYNC_LOCK_KEY = "vendor_balance:sync_lock"
SYNC_LOCK_TTL_SECONDS = 30
INFRA_HEALTH_KEY = "vendor_infrastructure:healthy"
INFRA_STATUS_KEY = "vendor_infrastructure:status"

CONSOLE_URLS = {
    "plivo": "https://console.plivo.com/billing/",
    "deepgram": "https://console.deepgram.com/project/",
    "elevenlabs": "https://elevenlabs.io/app/subscription",
    "smallest": "https://smallest.ai/dashboard",
    "openai": "https://platform.openai.com/settings/organization/billing/overview",
    "sarvam": "https://dashboard.sarvam.ai",
}

DEFAULT_THRESHOLDS = {
    "plivo": {"warning": 20.0, "critical": 2.0},
    "deepgram": {"warning": 20.0, "critical": 2.0},
    "elevenlabs": {"warning": 50000.0, "critical": 5000.0},
    "smallest": {"warning": 5.0, "critical": 1.0},
    "openai": {"warning": 20.0, "critical": 5.0},
    "sarvam": {"warning": 500.0, "critical": 50.0},
}


class VendorCheckResult(BaseModel):
    vendor: str
    display_name: str
    balance: float | None = None
    units: str
    quota_limit: float | None = None
    status: Literal["healthy", "warning", "critical", "payg_active", "not_configured", "error"]
    auto_recharge: bool = False
    overages_enabled: bool = False
    next_reset_at: datetime | None = None
    error_message: str | None = None
    raw_payload: dict[str, Any] | None = None
    console_url: str = ""
    warning_threshold: float = 0.0
    critical_threshold: float = 0.0
    checked_at: datetime


class VendorBalanceService:
    """Orchestrates multi-vendor credit balance checking, snapshot logging, and alerts."""

    def __init__(self, http_client: httpx.AsyncClient | None = None):
        self._client = http_client

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        return httpx.AsyncClient(timeout=10.0)

    async def _get_fallback_key_from_dograh(self, component: str, provider_name: str) -> str:
        """Fallback to resolve vendor API key from Dograh organization_configurations."""
        try:
            from services.dograh_client import DograhSessionLocal
            from sqlalchemy import text
            async with DograhSessionLocal() as dsession:
                res = await dsession.execute(
                    text("SELECT value FROM organization_configurations WHERE key = 'MODEL_CONFIGURATION_V2' ORDER BY id DESC LIMIT 10")
                )
                rows = res.scalars().all()
                for val in rows:
                    if isinstance(val, str):
                        try:
                            val = json.loads(val)
                        except Exception:
                            continue
                    if isinstance(val, dict):
                        pipeline = val.get("byok", {}).get("pipeline", {})
                        comp_cfg = pipeline.get(component, {})
                        provider = str(comp_cfg.get("provider", "")).lower()
                        if provider_name in provider and comp_cfg.get("api_key"):
                            return str(comp_cfg.get("api_key")).strip()
        except Exception as e:
            logger.debug(f"[VENDOR BALANCE] Fallback Dograh DB key lookup failed for {provider_name}: {e}")
        return ""

    # -------------------------------------------------------------------------
    # Vendor-Specific Checkers
    # -------------------------------------------------------------------------

    async def check_plivo(self, warning_threshold: float = 20.0, critical_threshold: float = 2.0) -> VendorCheckResult:
        auth_id = (
            getattr(settings, "TALKAR_PLIVO_AUTH_ID", "")
            or os.getenv("TALKAR_PLIVO_AUTH_ID", "")
            or os.getenv("PLIVO_AUTH_ID", "")
            or os.getenv("PLIVO_ACCOUNT_SID", "")
            or os.getenv("PLIVO_ID", "")
        ).strip()
        auth_token = (
            getattr(settings, "TALKAR_PLIVO_AUTH_TOKEN", "")
            or os.getenv("TALKAR_PLIVO_AUTH_TOKEN", "")
            or os.getenv("PLIVO_AUTH_TOKEN", "")
            or os.getenv("PLIVO_TOKEN", "")
        ).strip()
        now = datetime.now(timezone.utc)

        # Fallback: Auto-resolve from Dograh DB telephony_configurations if not in .env
        if not auth_id or not auth_token:
            try:
                from services.dograh_client import DograhSessionLocal
                from sqlalchemy import text
                async with DograhSessionLocal() as dsession:
                    t_res = await dsession.execute(
                        text("SELECT credentials FROM telephony_configurations WHERE LOWER(provider) LIKE '%plivo%' ORDER BY id ASC LIMIT 1")
                    )
                    t_row = t_res.scalar_one_or_none()
                    if t_row:
                        if isinstance(t_row, str):
                            try:
                                t_row = json.loads(t_row)
                            except Exception:
                                pass
                        if isinstance(t_row, dict):
                            auth_id = auth_id or str(t_row.get("auth_id") or t_row.get("authId") or t_row.get("account_sid") or "").strip()
                            auth_token = auth_token or str(t_row.get("auth_token") or t_row.get("authToken") or "").strip()
            except Exception as e:
                logger.debug(f"[VENDOR BALANCE] Could not auto-resolve Plivo credentials from Dograh DB: {e}")

        if not auth_id or not auth_token:
            return VendorCheckResult(
                vendor="plivo",
                display_name="Plivo Telephony",
                units="USD",
                status="not_configured",
                error_message="Set TALKAR_PLIVO_AUTH_ID and TALKAR_PLIVO_AUTH_TOKEN in .env",
                console_url=CONSOLE_URLS["plivo"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        url = f"https://api.plivo.com/v1/Account/{auth_id}/"
        client = await self._get_client()
        try:
            resp = await client.get(url, auth=(auth_id, auth_token))
            if resp.status_code != 200:
                return VendorCheckResult(
                    vendor="plivo",
                    display_name="Plivo Telephony",
                    units="USD",
                    status="error",
                    error_message=f"HTTP {resp.status_code}: {resp.text[:200]}",
                    console_url=CONSOLE_URLS["plivo"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            data = resp.json()
            raw_credits = data.get("cash_credits", 0.0)
            balance = float(raw_credits)
            currency = str(data.get("currency", "USD")).upper()
            auto_recharge = bool(data.get("auto_recharge", False))

            if balance <= critical_threshold:
                status = "critical"
            elif balance <= warning_threshold:
                status = "warning"
            else:
                status = "healthy"

            return VendorCheckResult(
                vendor="plivo",
                display_name="Plivo Telephony",
                balance=balance,
                units=currency,
                status=status,
                auto_recharge=auto_recharge,
                raw_payload=data,
                console_url=CONSOLE_URLS["plivo"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )
        except Exception as e:
            logger.error(f"[VENDOR BALANCE] Failed to fetch Plivo balance: {e}")
            return VendorCheckResult(
                vendor="plivo",
                display_name="Plivo Telephony",
                units="USD",
                status="error",
                error_message=str(e),
                console_url=CONSOLE_URLS["plivo"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    async def check_deepgram(self, warning_threshold: float = 20.0, critical_threshold: float = 2.0) -> VendorCheckResult:
        api_key = (
            getattr(settings, "TALKAR_DEEPGRAM_KEY", "")
            or os.getenv("TALKAR_DEEPGRAM_KEY", "")
            or os.getenv("DEEPGRAM_API_KEY", "")
            or os.getenv("DEEPGRAM_KEY", "")
        ).strip()
        project_id = (
            getattr(settings, "TALKAR_DEEPGRAM_PROJECT_ID", "")
            or os.getenv("TALKAR_DEEPGRAM_PROJECT_ID", "")
            or os.getenv("DEEPGRAM_PROJECT_ID", "")
        ).strip()
        now = datetime.now(timezone.utc)

        if not api_key:
            api_key = await self._get_fallback_key_from_dograh("stt", "deepgram")

        if not api_key:
            return VendorCheckResult(
                vendor="deepgram",
                display_name="Deepgram STT",
                units="USD",
                status="not_configured",
                error_message="TALKAR_DEEPGRAM_KEY not configured",
                console_url=CONSOLE_URLS["deepgram"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        client = await self._get_client()
        headers = {"Authorization": f"Token {api_key}"}

        try:
            bal_resp = None
            if project_id:
                bal_resp = await client.get(f"https://api.deepgram.com/v1/projects/{project_id}/balances", headers=headers)
                if bal_resp.status_code == 404:
                    # Configured project not found, try auto-discovery
                    project_id = ""

            if not project_id:
                proj_resp = await client.get("https://api.deepgram.com/v1/projects", headers=headers)
                if proj_resp.status_code == 200:
                    projects = proj_resp.json().get("projects", [])
                    if projects:
                        project_id = projects[0].get("project_id", "")
                elif proj_resp.status_code in (401, 403):
                    return VendorCheckResult(
                        vendor="deepgram",
                        display_name="Deepgram STT",
                        units="USD",
                        status="error",
                        error_message="Invalid Deepgram API Key or missing project permissions (STT-only key)",
                        console_url=CONSOLE_URLS["deepgram"],
                        warning_threshold=warning_threshold,
                        critical_threshold=critical_threshold,
                        checked_at=now,
                    )

            if not project_id:
                return VendorCheckResult(
                    vendor="deepgram",
                    display_name="Deepgram STT",
                    units="USD",
                    status="error",
                    error_message="No Deepgram project found or accessible with provided key",
                    console_url=CONSOLE_URLS["deepgram"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            # Query balances if not already queried
            if bal_resp is None:
                bal_resp = await client.get(f"https://api.deepgram.com/v1/projects/{project_id}/balances", headers=headers)

            if bal_resp.status_code == 403:
                # Key is verified and project discovered; STT is fully operational via card billing or key lacks billing-reader scope
                return VendorCheckResult(
                    vendor="deepgram",
                    display_name="Deepgram STT",
                    units="USD",
                    status="payg_active",
                    error_message="Active STT key (Account on postpaid card billing or key lacks billing-reader scope)",
                    console_url=f"https://console.deepgram.com/project/{project_id}",
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            if bal_resp.status_code != 200:
                return VendorCheckResult(
                    vendor="deepgram",
                    display_name="Deepgram STT",
                    units="USD",
                    status="error",
                    error_message=f"HTTP {bal_resp.status_code}: {bal_resp.text[:200]}",
                    console_url=CONSOLE_URLS["deepgram"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            bal_data = bal_resp.json()
            balances = bal_data.get("balances", [])

            # Edge Case: Pay-as-you-go credit card account has empty balances list
            if not balances:
                return VendorCheckResult(
                    vendor="deepgram",
                    display_name="Deepgram STT",
                    units="payg",
                    status="payg_active",
                    raw_payload=bal_data,
                    console_url=f"https://console.deepgram.com/project/{project_id}",
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            total_balance = sum(float(b.get("amount", 0.0)) for b in balances)
            units = balances[0].get("units", "USD") if balances else "USD"

            if total_balance <= critical_threshold:
                status = "critical"
            elif total_balance <= warning_threshold:
                status = "warning"
            else:
                status = "healthy"

            return VendorCheckResult(
                vendor="deepgram",
                display_name="Deepgram STT",
                balance=total_balance,
                units=units,
                status=status,
                raw_payload=bal_data,
                console_url=f"https://console.deepgram.com/project/{project_id}",
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )
        except Exception as e:
            logger.error(f"[VENDOR BALANCE] Failed to fetch Deepgram balance: {e}")
            return VendorCheckResult(
                vendor="deepgram",
                display_name="Deepgram STT",
                units="USD",
                status="error",
                error_message=str(e),
                console_url=CONSOLE_URLS["deepgram"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    async def check_elevenlabs(self, warning_threshold: float = 50000.0, critical_threshold: float = 5000.0) -> VendorCheckResult:
        api_key = (
            getattr(settings, "TALKAR_ELEVENLABS_KEY", "")
            or os.getenv("TALKAR_ELEVENLABS_KEY", "")
            or os.getenv("ELEVENLABS_API_KEY", "")
            or os.getenv("ELEVENLABS_KEY", "")
        ).strip()
        now = datetime.now(timezone.utc)

        if not api_key:
            api_key = await self._get_fallback_key_from_dograh("tts", "elevenlabs")

        if not api_key:
            return VendorCheckResult(
                vendor="elevenlabs",
                display_name="ElevenLabs Voice TTS",
                units="characters",
                status="not_configured",
                error_message="TALKAR_ELEVENLABS_KEY not configured",
                console_url=CONSOLE_URLS["elevenlabs"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        client = await self._get_client()
        headers = {"xi-api-key": api_key}
        url = "https://api.elevenlabs.io/v1/user/subscription"

        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return VendorCheckResult(
                    vendor="elevenlabs",
                    display_name="ElevenLabs Voice TTS",
                    units="characters",
                    status="error",
                    error_message=f"HTTP {resp.status_code}: {resp.text[:200]}",
                    console_url=CONSOLE_URLS["elevenlabs"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            data = resp.json()
            used_chars = int(data.get("character_count", 0))
            limit_chars = int(data.get("character_limit", 0))
            remaining = max(0, limit_chars - used_chars)
            overages_enabled = bool(data.get("can_extend_character_limit", False))
            sub_status = str(data.get("status", "active")).lower()

            reset_unix = data.get("next_character_count_reset_unix")
            next_reset_at = datetime.fromtimestamp(reset_unix, tz=timezone.utc) if reset_unix else None

            # Edge Case: Account is past due or blocked
            if sub_status in ("blocked", "past_due"):
                status = "critical"
            elif remaining <= critical_threshold:
                # If overages are allowed, account won't crash hard, but still warn
                status = "warning" if overages_enabled else "critical"
            elif remaining <= warning_threshold:
                status = "warning"
            else:
                status = "healthy"

            return VendorCheckResult(
                vendor="elevenlabs",
                display_name="ElevenLabs Voice TTS",
                balance=float(remaining),
                units="characters",
                quota_limit=float(limit_chars),
                status=status,
                overages_enabled=overages_enabled,
                next_reset_at=next_reset_at,
                raw_payload=data,
                console_url=CONSOLE_URLS["elevenlabs"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )
        except Exception as e:
            logger.error(f"[VENDOR BALANCE] Failed to fetch ElevenLabs balance: {e}")
            return VendorCheckResult(
                vendor="elevenlabs",
                display_name="ElevenLabs Voice TTS",
                units="characters",
                status="error",
                error_message=str(e),
                console_url=CONSOLE_URLS["elevenlabs"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    async def check_smallest(self, warning_threshold: float = 500.0, critical_threshold: float = 50.0) -> VendorCheckResult:
        api_key = (
            getattr(settings, "TALKAR_SMALLEST_AI_KEY", "")
            or getattr(settings, "TALKAR_SMALLEST_KEY", "")
            or os.getenv("TALKAR_SMALLEST_AI_KEY", "")
            or os.getenv("TALKAR_SMALLEST_KEY", "")
            or os.getenv("SMALLEST_AI_KEY", "")
            or os.getenv("SMALLEST_KEY", "")
            or os.getenv("SMALLEST_API_KEY", "")
        ).strip()
        now = datetime.now(timezone.utc)

        if not api_key:
            api_key = await self._get_fallback_key_from_dograh("tts", "smallest")

        if not api_key:
            return VendorCheckResult(
                vendor="smallest",
                display_name="Smallest AI (Waves TTS)",
                units="credits",
                status="not_configured",
                error_message="TALKAR_SMALLEST_AI_KEY not configured",
                console_url=CONSOLE_URLS["smallest"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        client = await self._get_client()
        headers = {"Authorization": f"Bearer {api_key}"}

        # Official Smallest AI wallet balance & credits endpoints, with fallbacks
        endpoints = [
            "https://api.smallest.ai/payment/v1/credits/balance",
            "https://api.smallest.ai/atoms/v1/user/subscription",
            "https://api.smallest.ai/payment/v1/credits/usage/breakdown",
            "https://api.smallest.ai/atoms/v1/billing/credit-balance",
        ]

        data = None
        last_error = None
        for endpoint in endpoints:
            try:
                resp = await client.get(endpoint, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    break
                elif resp.status_code in (401, 403):
                    last_error = f"Authentication failed: HTTP {resp.status_code}"
                    break
                else:
                    last_error = f"HTTP {resp.status_code}: {resp.text[:150]}"
            except Exception as e:
                last_error = str(e)

        if data is None:
            return VendorCheckResult(
                vendor="smallest",
                display_name="Smallest AI (Waves TTS)",
                units="USD",
                status="error",
                error_message=last_error or "Smallest AI endpoints unreachable",
                console_url=CONSOLE_URLS["smallest"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        try:
            # Handles wrapped {"status": true, "data": {...}} and raw dict
            sub_data = data.get("data", {}) if isinstance(data.get("data"), dict) else data

            is_usd = False
            if sub_data.get("creditBalance") is not None:
                raw_bal = sub_data.get("creditBalance")
                is_usd = True
            elif sub_data.get("currentCredits") is not None:
                raw_bal = sub_data.get("currentCredits")
            elif sub_data.get("credits") is not None:
                raw_bal = sub_data.get("credits")
            elif sub_data.get("credit_balance") is not None:
                raw_bal = sub_data.get("credit_balance")
            elif sub_data.get("remaining_credits") is not None:
                raw_bal = sub_data.get("remaining_credits")
            elif sub_data.get("balance") is not None:
                raw_bal = sub_data.get("balance")
            else:
                raw_bal = data.get("creditBalance")
                if raw_bal is not None:
                    is_usd = True
                else:
                    raw_bal = data.get("currentCredits")

            if raw_bal is None:
                # If subscription is active without a numeric credits field (e.g. enterprise post-paid)
                if sub_data.get("subscriptionActive") is True:
                    return VendorCheckResult(
                        vendor="smallest",
                        display_name="Smallest AI (Waves TTS)",
                        units="USD" if is_usd else "credits",
                        status="payg_active",
                        error_message="Active Subscription (Post-paid / Enterprise)",
                        console_url=CONSOLE_URLS["smallest"],
                        warning_threshold=warning_threshold,
                        critical_threshold=critical_threshold,
                        checked_at=now,
                    )
                balance = 0.0
            else:
                balance = round(float(raw_bal), 2)

            units = "USD" if is_usd else "credits"
            effective_warning = 5.0 if (is_usd and warning_threshold >= 100.0) else warning_threshold
            effective_critical = 1.0 if (is_usd and critical_threshold >= 50.0) else critical_threshold

            quota_limit = None
            if not is_usd and sub_data.get("totalCredits") is not None:
                try:
                    quota_limit = float(sub_data.get("totalCredits"))
                except (ValueError, TypeError):
                    pass

            next_reset_at = None
            renewal_date_str = sub_data.get("renewalDate")
            if renewal_date_str and isinstance(renewal_date_str, str):
                try:
                    next_reset_at = datetime.fromisoformat(renewal_date_str.replace("Z", "+00:00"))
                except Exception:
                    pass

            if balance <= effective_critical:
                status = "critical"
            elif balance <= effective_warning:
                status = "warning"
            else:
                status = "healthy"

            return VendorCheckResult(
                vendor="smallest",
                display_name="Smallest AI (Waves TTS)",
                balance=balance,
                units=units,
                quota_limit=quota_limit,
                status=status,
                next_reset_at=next_reset_at,
                raw_payload=data,
                console_url=CONSOLE_URLS["smallest"],
                warning_threshold=effective_warning,
                critical_threshold=effective_critical,
                checked_at=now,
            )
        except Exception as e:
            return VendorCheckResult(
                vendor="smallest",
                display_name="Smallest AI (Waves TTS)",
                units="USD",
                status="error",
                error_message=f"Failed to parse Smallest response: {e}",
                console_url=CONSOLE_URLS["smallest"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    async def check_openai(self, warning_threshold: float = 20.0, critical_threshold: float = 5.0) -> VendorCheckResult:
        admin_key = (
            getattr(settings, "TALKAR_OPENAI_ADMIN_KEY", "")
            or os.getenv("TALKAR_OPENAI_ADMIN_KEY", "")
            or os.getenv("OPENAI_ADMIN_KEY", "")
        ).strip()
        api_key = (
            getattr(settings, "TALKAR_OPENAI_KEY", "")
            or getattr(settings, "OPENAI_API_KEY", "")
            or os.getenv("TALKAR_OPENAI_KEY", "")
            or os.getenv("OPENAI_API_KEY", "")
            or os.getenv("OPENAI_KEY", "")
        ).strip()
        now = datetime.now(timezone.utc)

        if not admin_key and not api_key:
            api_key = await self._get_fallback_key_from_dograh("llm", "openai")

        if not admin_key and not api_key:
            return VendorCheckResult(
                vendor="openai",
                display_name="OpenAI Intelligence",
                units="USD",
                status="not_configured",
                error_message="TALKAR_OPENAI_KEY or TALKAR_OPENAI_ADMIN_KEY not configured",
                console_url=CONSOLE_URLS["openai"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        client = await self._get_client()

        # 1. Prioritize Admin Key to fetch exact Month-to-Date (MTD) organization spend
        if admin_key:
            try:
                admin_headers = {
                    "Authorization": f"Bearer {admin_key}",
                    "Content-Type": "application/json",
                }
                month_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
                start_time = int(month_start.timestamp())
                cost_url = f"https://api.openai.com/v1/organization/costs?start_time={start_time}&bucket_width=1d&limit=31"
                cost_resp = await client.get(cost_url, headers=admin_headers)

                if cost_resp.status_code == 200:
                    cost_data = cost_resp.json()
                    total_spent = 0.0
                    for bucket in cost_data.get("data", []):
                        for res in bucket.get("results", []):
                            amt = res.get("amount", {}).get("value", 0.0)
                            total_spent += float(amt)

                    total_spent = round(total_spent, 2)
                    month_name = now.strftime("%B")
                    return VendorCheckResult(
                        vendor="openai",
                        display_name="OpenAI Intelligence",
                        balance=total_spent,
                        units="USD",
                        status="healthy",
                        raw_payload=cost_data,
                        error_message=f"${total_spent:.2f} MTD spend in {month_name}",
                        console_url="https://platform.openai.com/settings/organization/billing/overview",
                        warning_threshold=warning_threshold,
                        critical_threshold=critical_threshold,
                        checked_at=now,
                    )
                else:
                    logger.warning(f"[VENDOR BALANCE] OpenAI Admin Key query returned HTTP {cost_resp.status_code}: {cost_resp.text[:150]}")
            except Exception as e:
                logger.warning(f"[VENDOR BALANCE] Failed to fetch OpenAI costs with admin key: {e}")

        # 2. Fallback to standard API key validation
        headers = {"Authorization": f"Bearer {api_key}"}

        try:
            # 1. Query /v1/me to verify user & org
            me_resp = await client.get("https://api.openai.com/v1/me", headers=headers)
            if me_resp.status_code == 200:
                me_data = me_resp.json()
                orgs = me_data.get("orgs", {}).get("data", [])
                org_title = orgs[0].get("title", "Active Org") if orgs else "Active Org"
                return VendorCheckResult(
                    vendor="openai",
                    display_name="OpenAI Intelligence",
                    units="USD",
                    status="payg_active",
                    error_message=f"Active ({org_title}) • Postpaid Card Billed",
                    raw_payload=me_data,
                    console_url=CONSOLE_URLS["openai"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )

            # 2. Fallback to /v1/models
            models_resp = await client.get("https://api.openai.com/v1/models", headers=headers)
            if models_resp.status_code == 200:
                return VendorCheckResult(
                    vendor="openai",
                    display_name="OpenAI Intelligence",
                    units="USD",
                    status="payg_active",
                    error_message="Active STT/LLM Key • Postpaid Card Billed",
                    console_url=CONSOLE_URLS["openai"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            elif models_resp.status_code in (401, 403):
                return VendorCheckResult(
                    vendor="openai",
                    display_name="OpenAI Intelligence",
                    units="USD",
                    status="error",
                    error_message=f"Authentication failed: HTTP {models_resp.status_code}",
                    console_url=CONSOLE_URLS["openai"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            else:
                return VendorCheckResult(
                    vendor="openai",
                    display_name="OpenAI Intelligence",
                    units="USD",
                    status="error",
                    error_message=f"HTTP {models_resp.status_code}: {models_resp.text[:150]}",
                    console_url=CONSOLE_URLS["openai"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
        except Exception as e:
            return VendorCheckResult(
                vendor="openai",
                display_name="OpenAI Intelligence",
                units="USD",
                status="error",
                error_message=str(e),
                console_url=CONSOLE_URLS["openai"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    async def check_sarvam(self, warning_threshold: float = 500.0, critical_threshold: float = 50.0) -> VendorCheckResult:
        api_key = (
            getattr(settings, "TALKAR_SARVAM_KEY", "")
            or getattr(settings, "SARVAM_API_KEY", "")
            or os.getenv("TALKAR_SARVAM_KEY", "")
            or os.getenv("SARVAM_API_KEY", "")
            or os.getenv("SARVAM_KEY", "")
        ).strip()
        now = datetime.now(timezone.utc)

        if not api_key:
            api_key = await self._get_fallback_key_from_dograh("llm", "sarvam")
        if not api_key:
            api_key = await self._get_fallback_key_from_dograh("stt", "sarvam")

        if not api_key:
            return VendorCheckResult(
                vendor="sarvam",
                display_name="Sarvam AI",
                units="credits",
                status="not_configured",
                error_message="TALKAR_SARVAM_KEY not configured",
                console_url=CONSOLE_URLS["sarvam"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

        client = await self._get_client()
        headers = {
            "api-subscription-key": api_key,
            "Authorization": f"Bearer {api_key}",
        }

        try:
            # Note: Sarvam does not provide a public REST API endpoint to query numeric wallet balance.
            # (GET /v1/models is public and returns 200 even with an invalid key).
            # To strictly verify authentication credentials and quota status without consuming tokens,
            # we send a payload probe to /v1/chat/completions:
            # - Invalid / missing key -> HTTP 403 (invalid_api_key_error)
            # - Credits exhausted (0 balance) -> HTTP 402 (insufficient_quota_error)
            # - Valid key with active credits -> HTTP 400 (invalid_request_error, zero tokens consumed)
            probe_resp = await client.post(
                "https://api.sarvam.ai/v1/chat/completions",
                headers=headers,
                json={},
            )
            if probe_resp.status_code == 400 and "invalid_request_error" in probe_resp.text:
                return VendorCheckResult(
                    vendor="sarvam",
                    display_name="Sarvam AI",
                    units="credits",
                    status="healthy",
                    error_message="Active Prepaid Credits • Verified via Sarvam Gateway",
                    console_url=CONSOLE_URLS["sarvam"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            elif probe_resp.status_code == 402:
                # Sarvam returns 402 Insufficient Quota when prepaid credits are exhausted
                return VendorCheckResult(
                    vendor="sarvam",
                    display_name="Sarvam AI",
                    balance=0.0,
                    units="credits",
                    status="critical",
                    error_message="Insufficient Quota / Credits Exhausted • Top up on dashboard.sarvam.ai",
                    console_url=CONSOLE_URLS["sarvam"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            elif probe_resp.status_code in (401, 403):
                return VendorCheckResult(
                    vendor="sarvam",
                    display_name="Sarvam AI",
                    units="credits",
                    status="error",
                    error_message=f"Authentication failed: Invalid Sarvam API key (HTTP {probe_resp.status_code})",
                    console_url=CONSOLE_URLS["sarvam"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            elif probe_resp.status_code == 200:
                return VendorCheckResult(
                    vendor="sarvam",
                    display_name="Sarvam AI",
                    units="credits",
                    status="healthy",
                    error_message="Active Prepaid Credits • Verified via Sarvam Gateway",
                    console_url=CONSOLE_URLS["sarvam"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
            else:
                return VendorCheckResult(
                    vendor="sarvam",
                    display_name="Sarvam AI",
                    units="credits",
                    status="error",
                    error_message=f"HTTP {probe_resp.status_code}: {probe_resp.text[:150]}",
                    console_url=CONSOLE_URLS["sarvam"],
                    warning_threshold=warning_threshold,
                    critical_threshold=critical_threshold,
                    checked_at=now,
                )
        except Exception as e:
            logger.error(f"[VENDOR BALANCE] Failed to check Sarvam AI: {e}")
            return VendorCheckResult(
                vendor="sarvam",
                display_name="Sarvam AI",
                units="credits",
                status="error",
                error_message=str(e),
                console_url=CONSOLE_URLS["sarvam"],
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
                checked_at=now,
            )

    # -------------------------------------------------------------------------
    # Aggregation & Alert Pipeline
    # -------------------------------------------------------------------------

    async def sync_all_vendors(self, force: bool = False) -> dict[str, Any]:
        """Runs concurrent checks on all providers, saves snapshots, handles debouncing & alerts."""
        redis_conn = await redis_client.get_redis()

        # Distributed lock prevents concurrent polling storms
        lock_acquired = False
        if redis_conn:
            try:
                lock_acquired = bool(await redis_conn.set(SYNC_LOCK_KEY, "locked", nx=True, ex=SYNC_LOCK_TTL_SECONDS))
                if not lock_acquired and not force:
                    logger.info("[VENDOR BALANCE] Sync in progress by another worker. Returning cached snapshot.")
                    return await self.get_latest_summary()
            except Exception as e:
                logger.warning(f"[VENDOR BALANCE] Redis lock check failed: {e}")

        try:
            # 1. Load active thresholds from DB
            thresholds = dict(DEFAULT_THRESHOLDS)
            async with AsyncSessionLocal() as session:
                states_res = await session.execute(select(VendorAlertState))
                for row in states_res.scalars().all():
                    thresholds[row.vendor] = {
                        "warning": float(row.warning_threshold),
                        "critical": float(row.critical_threshold),
                    }

            # 2. Execute parallel checks
            p_task = self.check_plivo(thresholds["plivo"]["warning"], thresholds["plivo"]["critical"])
            d_task = self.check_deepgram(thresholds["deepgram"]["warning"], thresholds["deepgram"]["critical"])
            e_task = self.check_elevenlabs(thresholds["elevenlabs"]["warning"], thresholds["elevenlabs"]["critical"])
            s_task = self.check_smallest(thresholds["smallest"]["warning"], thresholds["smallest"]["critical"])
            o_task = self.check_openai(thresholds.get("openai", {}).get("warning", 20.0), thresholds.get("openai", {}).get("critical", 5.0))
            sa_th = thresholds.get("sarvam", DEFAULT_THRESHOLDS["sarvam"])
            sa_task = self.check_sarvam(sa_th["warning"], sa_th["critical"])

            results: list[VendorCheckResult] = await asyncio.gather(p_task, d_task, e_task, s_task, o_task, sa_task)

            # 3. Store snapshots and process alert states
            now = datetime.now(timezone.utc)
            all_healthy = True

            async with AsyncSessionLocal() as session:
                for res in results:
                    # Save historical snapshot
                    snap = VendorBalanceSnapshot(
                        vendor=res.vendor,
                        balance_numeric=res.balance,
                        units=res.units,
                        quota_limit=res.quota_limit,
                        status=res.status,
                        auto_recharge_enabled=res.auto_recharge,
                        overages_enabled=res.overages_enabled,
                        next_reset_at=res.next_reset_at,
                        error_message=res.error_message,
                        raw_payload=res.raw_payload,
                        checked_at=now,
                    )
                    session.add(snap)

                    if res.status in ("warning", "critical"):
                        all_healthy = False

                    # Process alert transitions & cooldowns
                    await self._evaluate_and_dispatch_alert(session, res, now)

                await session.commit()

            # 4. Evaluate $1.00 Platform Safety Floor & Cache status in Redis
            from services.platform_safety_service import PlatformSafetyService
            safety_service = PlatformSafetyService()
            safety_state = await safety_service.evaluate_vendor_results(results)
            overrides = await safety_service.get_active_overrides()

            summary = self._build_summary(results, now)
            self._apply_override_overlay(summary, overrides)
            summary["platform_safety"] = safety_state
            if redis_conn:
                try:
                    await redis_conn.set(INFRA_HEALTH_KEY, "true" if (all_healthy and not safety_state.get("is_shutdown")) else "false", ex=3600)
                    await redis_conn.set(INFRA_STATUS_KEY, json.dumps(summary, default=str), ex=3600)
                except Exception as e:
                    logger.debug(f"[VENDOR BALANCE] Failed to cache Redis status: {e}")

            return summary

        finally:
            if lock_acquired and redis_conn:
                try:
                    await redis_conn.delete(SYNC_LOCK_KEY)
                except Exception:
                    pass

    async def _evaluate_and_dispatch_alert(
        self, session: Any, result: VendorCheckResult, now: datetime
    ) -> None:
        """Applies 10% hysteresis, cooldown rules, and triggers email notifications."""
        if result.status in ("not_configured", "error", "payg_active"):
            return

        state = await session.get(VendorAlertState, result.vendor)
        if not state:
            state = VendorAlertState(
                vendor=result.vendor,
                current_tier="healthy",
                warning_threshold=result.warning_threshold,
                critical_threshold=result.critical_threshold,
            )
            session.add(state)
            await session.flush()

        prev_tier = state.current_tier or "healthy"
        new_tier = result.status  # "healthy", "warning", or "critical"

        # 10% Hysteresis rule for recovery:
        # If currently in warning/critical, only recover to healthy if balance is >= 110% of warning threshold
        if prev_tier in ("warning", "critical") and new_tier == "healthy":
            recovery_target = float(state.warning_threshold) * 1.10
            if result.balance is not None and result.balance < recovery_target:
                # Keep in warning until safely past hysteresis buffer
                new_tier = "warning"

        # Check 24-hour window cap (Max 3 emails per 24 hours)
        window_start = state.window_start_at or now
        if now - window_start > timedelta(hours=24):
            state.alerts_sent_in_window = 0
            state.window_start_at = now

        should_alert = False
        alert_reason = ""

        if new_tier != prev_tier:
            # Immediate alert on state transition
            if new_tier in ("warning", "critical"):
                should_alert = True
                alert_reason = f"Transitioned from {prev_tier} to {new_tier}"
            elif prev_tier in ("warning", "critical") and new_tier == "healthy":
                # Recovery notification
                should_alert = True
                alert_reason = "Recovered to healthy"
        elif new_tier in ("warning", "critical"):
            # Cooldown reminder check
            cooldown_hrs = 4 if new_tier == "critical" else 12
            last_sent = state.last_alert_sent_at
            if last_sent is None or (now - last_sent) >= timedelta(hours=cooldown_hrs):
                if state.alerts_sent_in_window < 3:
                    should_alert = True
                    alert_reason = f"Periodic reminder (cooldown {cooldown_hrs}h expired)"

        # Dispatch alert if qualified
        if should_alert:
            dispatch_tier = "recovered" if new_tier == "healthy" else new_tier
            active_threshold = float(state.critical_threshold if dispatch_tier == "critical" else state.warning_threshold)
            try:
                sent = await send_vendor_balance_alert(
                    vendor=result.vendor,
                    display_name=result.display_name,
                    tier=dispatch_tier,
                    balance=result.balance,
                    units=result.units,
                    threshold=active_threshold,
                    auto_recharge=result.auto_recharge,
                    overages_enabled=result.overages_enabled,
                    next_reset_at=result.next_reset_at,
                    console_url=result.console_url,
                )
                if sent:
                    state.last_alert_sent_at = now
                    state.last_alert_tier = dispatch_tier
                    state.alerts_sent_in_window = (state.alerts_sent_in_window or 0) + 1
                    state.last_delivery_status = "success"
                    state.last_delivery_error = None
                    logger.info(f"[VENDOR BALANCE ALERT] Sent {dispatch_tier} email for {result.vendor}: {alert_reason}")
                else:
                    state.last_delivery_status = "failed"
                    state.last_delivery_error = "SMTP delivery returned false"
            except Exception as e:
                state.last_delivery_status = "failed"
                state.last_delivery_error = str(e)
                logger.error(f"[VENDOR BALANCE ALERT] Delivery error for {result.vendor}: {e}")

        state.current_tier = new_tier
        state.updated_at = now

    @staticmethod
    def _apply_override_overlay(summary: dict[str, Any], overrides: dict[str, dict[str, Any]]) -> None:
        """Overlay active $1 test overrides in memory without mutating DB snapshots (EC-25)."""
        if not overrides:
            return
        vendors = summary.get("vendors", {})
        for v_name, ov in overrides.items():
            if v_name in vendors:
                sim_bal = float(ov.get("balance_usd", 0.99))
                vendors[v_name]["balance"] = sim_bal
                vendors[v_name]["units"] = "USD"
                vendors[v_name]["status"] = "critical" if sim_bal < 1.0 else vendors[v_name].get("status", "healthy")
                vendors[v_name]["test_override"] = True
                vendors[v_name]["test_override_expires_at"] = ov.get("expires_at")
                vendors[v_name]["error_message"] = f"TEST OVERRIDE (${sim_bal:.2f} USD simulated)"
        summary["overall_healthy"] = all(
            v.get("status") in ("healthy", "payg_active", "not_configured") for v in vendors.values()
        )

    def _build_summary(self, results: list[VendorCheckResult], checked_at: datetime) -> dict[str, Any]:
        vendors_dict = {}
        for r in results:
            vendors_dict[r.vendor] = {
                "vendor": r.vendor,
                "display_name": r.display_name,
                "balance": r.balance,
                "units": r.units,
                "quota_limit": r.quota_limit,
                "status": r.status,
                "auto_recharge": r.auto_recharge,
                "overages_enabled": r.overages_enabled,
                "next_reset_at": r.next_reset_at.isoformat() if r.next_reset_at else None,
                "error_message": r.error_message,
                "console_url": r.console_url,
                "warning_threshold": r.warning_threshold,
                "critical_threshold": r.critical_threshold,
                "checked_at": r.checked_at.isoformat(),
            }

        return {
            "updated_at": checked_at.isoformat(),
            "overall_healthy": all(r.status in ("healthy", "payg_active", "not_configured") for r in results),
            "vendors": vendors_dict,
        }

    async def get_latest_summary(self) -> dict[str, Any]:
        """Returns the most recent snapshot for each vendor from database."""
        now = datetime.now(timezone.utc)
        display_names = {
            "plivo": "Plivo Telephony",
            "deepgram": "Deepgram STT",
            "elevenlabs": "ElevenLabs Voice TTS",
            "smallest": "Smallest AI (Waves TTS)",
            "openai": "OpenAI Intelligence",
            "sarvam": "Sarvam AI",
        }

        try:
            async with AsyncSessionLocal() as session:
                # Get latest snapshot per vendor
                vendors_dict = {}
                for vendor_name in ("plivo", "deepgram", "elevenlabs", "smallest", "openai", "sarvam"):
                    snap_res = await session.execute(
                        select(VendorBalanceSnapshot)
                        .where(VendorBalanceSnapshot.vendor == vendor_name)
                        .order_by(desc(VendorBalanceSnapshot.checked_at))
                        .limit(1)
                    )
                    snap = snap_res.scalars().first()

                    state_res = await session.execute(select(VendorAlertState).where(VendorAlertState.vendor == vendor_name))
                    state = state_res.scalars().first()

                    warning_th = float(state.warning_threshold) if state else DEFAULT_THRESHOLDS[vendor_name]["warning"]
                    critical_th = float(state.critical_threshold) if state else DEFAULT_THRESHOLDS[vendor_name]["critical"]

                    if snap:
                        vendors_dict[vendor_name] = {
                            "vendor": vendor_name,
                            "display_name": display_names[vendor_name],
                            "balance": float(snap.balance_numeric) if snap.balance_numeric is not None else None,
                            "units": snap.units,
                            "quota_limit": float(snap.quota_limit) if snap.quota_limit is not None else None,
                            "status": snap.status,
                            "auto_recharge": snap.auto_recharge_enabled or False,
                            "overages_enabled": snap.overages_enabled or False,
                            "next_reset_at": snap.next_reset_at.isoformat() if snap.next_reset_at else None,
                            "error_message": snap.error_message,
                            "console_url": CONSOLE_URLS[vendor_name],
                            "warning_threshold": warning_th,
                            "critical_threshold": critical_th,
                            "checked_at": snap.checked_at.isoformat() if snap.checked_at else now.isoformat(),
                        }
                    else:
                        vendors_dict[vendor_name] = {
                            "vendor": vendor_name,
                            "display_name": display_names[vendor_name],
                            "balance": None,
                            "units": "units",
                            "status": "not_configured",
                            "console_url": CONSOLE_URLS[vendor_name],
                            "warning_threshold": warning_th,
                            "critical_threshold": critical_th,
                            "checked_at": now.isoformat(),
                        }

                summary = {
                    "updated_at": now.isoformat(),
                    "overall_healthy": all(
                        v["status"] in ("healthy", "payg_active", "not_configured") for v in vendors_dict.values()
                    ),
                    "vendors": vendors_dict,
                }
                try:
                    from services.platform_safety_service import PlatformSafetyService
                    safety_service = PlatformSafetyService()
                    overrides = await safety_service.get_active_overrides()
                    self._apply_override_overlay(summary, overrides)
                    summary["platform_safety"] = await safety_service.get_cached_or_db_state(db=session)
                except Exception as e:
                    logger.debug(f"[VENDOR BALANCE] Safety overlay failed: {e}")
                return summary
        except Exception as e:
            logger.error(f"[VENDOR BALANCE] Failed to get latest summary from DB: {e}")
            return {
                "updated_at": now.isoformat(),
                "overall_healthy": True,
                "vendors": {
                    v: {
                        "vendor": v,
                        "display_name": display_names[v],
                        "balance": None,
                        "units": "units",
                        "status": "not_configured",
                        "console_url": CONSOLE_URLS[v],
                        "warning_threshold": DEFAULT_THRESHOLDS[v]["warning"],
                        "critical_threshold": DEFAULT_THRESHOLDS[v]["critical"],
                        "checked_at": now.isoformat(),
                        "error_message": "Initializing vendor balance snapshot store...",
                    }
                    for v in display_names
                },
            }
