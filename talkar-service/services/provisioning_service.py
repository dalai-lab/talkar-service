import logging
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from db.models import Customer, Subscription, Wallet
from services import dograh_client, razorpay_client, notification_service
from config import settings

logger = logging.getLogger(__name__)

import datetime


def build_talkar_stack_model_config(
    stack: str,
    existing_cfg: dict | None = None,
    default_voice_id: str | None = None,
) -> dict:
    """Build golden-rule MODEL_CONFIGURATION_V2 for a branded Talkar stack."""
    if stack not in ("swadeshi", "swadeshi_pro", "passport", "passport_pro"):
        raise ValueError(f"Unsupported talkar_stack: {stack}")

    sarvam_key = settings.TALKAR_SARVAM_KEY or ""
    openai_key = getattr(settings, "TALKAR_OPENAI_KEY", "") or ""
    if not sarvam_key:
        raise ValueError("Missing TALKAR_SARVAM_KEY for Talkar stack provisioning")
    if not openai_key:
        raise ValueError("Missing TALKAR_OPENAI_KEY for extraction_llm provisioning")

    existing_pipeline = (
        ((existing_cfg or {}).get("byok") or {}).get("pipeline") or {}
        if isinstance(existing_cfg, dict) and existing_cfg.get("mode") == "byok"
        else {}
    )
    existing_tts = existing_pipeline.get("tts") or {}

    llm_cfg = {
        "provider": "sarvam",
        "model": "sarvam-105b-conversations",
        "temperature": 0.3,
        "api_key": sarvam_key,
    }
    extraction_cfg = {
        "provider": "openai",
        "model": "gpt-4.1-mini",
        "temperature": 0.5,
        "api_key": openai_key,
    }

    if stack in ("swadeshi", "swadeshi_pro"):
        smallest_key = settings.TALKAR_SMALLEST_AI_KEY or ""
        if not smallest_key:
            raise ValueError("Missing TALKAR_SMALLEST_AI_KEY for Swadeshi stack provisioning")
        preserved_voice = (
            existing_tts.get("voice")
            if existing_tts.get("provider") == "smallest" and existing_tts.get("voice")
            else (default_voice_id or "mishka")
        )
        tts_cfg = {
            "provider": "smallest",
            "model": "lightning_v3.1_pro",
            "speed": 1.0,
            "word_timestamps": True,
            "voice": preserved_voice,
            "api_key": smallest_key,
        }
        stt_cfg = {
            "provider": "sarvam",
            "model": "saaras:v4-legacy",
            "start_speech_volume_threshold": -42.0,
            "positive_speech_threshold": 0.65,
            "min_speech_frames": 2,
            "high_vad_sensitivity": False,
            "mode": "transcribe",
            "language": "unknown",
            "api_key": sarvam_key,
        }
    else:
        deepgram_key = settings.TALKAR_DEEPGRAM_KEY or ""
        if not deepgram_key:
            raise ValueError("Missing TALKAR_DEEPGRAM_KEY for Passport stack provisioning")
        tts_cfg = {
            "provider": "deepgram",
            "model": "aura-2-thalia-en",
            "api_key": deepgram_key,
        }
        if existing_tts.get("provider") == "deepgram" and existing_tts.get("voice"):
            tts_cfg["voice"] = existing_tts["voice"]
        else:
            tts_cfg["voice"] = "aura-2-thalia-en"
        stt_cfg = {
            "provider": "deepgram",
            "model": "nova-3-general",
            "language": "multi",
            "api_key": deepgram_key,
        }

    stack_tier = "pro" if stack.endswith("_pro") else "standard"
    pipeline = {
        **existing_pipeline,
        "llm": llm_cfg,
        "tts": tts_cfg,
        "stt": stt_cfg,
        "extraction_llm": extraction_cfg,
    }
    return {
        "version": 2,
        "mode": "byok",
        "stack_tier": stack_tier,
        "byok": {
            "mode": "pipeline",
            "pipeline": pipeline,
        },
    }


async def run_provisioning(customer_id: int, plan: str = None, db: AsyncSession = None) -> None:
    """Orchestrates the entire Talkar -> Dograh engine setup phase synchronously.
    
    Can be called with an existing db session (e.g. from webhook handler)
    or without one (e.g. from admin retry endpoint) — in which case it creates its own.
    """
    from db.session import AsyncSessionLocal
    
    own_session = db is None
    if own_session:
        session_cm = AsyncSessionLocal()
        db = await session_cm.__aenter__()
    
    try:
        result = await db.execute(select(Customer).where(Customer.id == customer_id))
        customer = result.scalar_one_or_none()
        if not customer:
            logger.error(f"Provisioning failed: Customer {customer_id} not found")
            return

        # Resolve tier from DB
        tier = plan
        master_sub = None
        if customer.billing_org_id:
            master_sub_res = await db.execute(select(Subscription).where(Subscription.customer_id == customer.billing_org_id))
            master_sub = master_sub_res.scalar_one_or_none()
            if not tier:
                # If tier was not explicitly passed, check approved_tier in onboarding_form
                tier = customer.onboarding_form.get("approved_tier") if customer.onboarding_form else None
            if not tier and master_sub:
                # Fallback to master plan
                tier = master_sub.plan
        
        if not tier:
            tier = customer.onboarding_form.get("approved_tier") if customer.onboarding_form else None
            if not tier:
                # Fallback for old rows
                tier = customer.onboarding_form.get("approved_plan", "starter") if customer.onboarding_form else "starter"

        logger.info(f"Starting provisioning for customer {customer_id} with tier {tier}")
        
        from config import resolve_tier_config, TIER_CONFIG
        sub_res = await db.execute(select(Subscription).where(Subscription.customer_id == customer.id))
        sub = sub_res.scalar_one_or_none()
        
        if customer.billing_org_id:
            if not master_sub:
                master_sub_res = await db.execute(select(Subscription).where(Subscription.customer_id == customer.billing_org_id))
                master_sub = master_sub_res.scalar_one_or_none()
            # If the sub-org's tier is custom and master has custom plan, inherit custom config
            if tier == "custom" and master_sub and master_sub.plan == "custom":
                tier_cfg = resolve_tier_config(master_sub)
            else:
                tier_cfg = resolve_tier_config(tier)
        elif sub:
            tier_cfg = resolve_tier_config(sub)
        else:
            tier_cfg = resolve_tier_config(tier)

        # Step 1: Overwrite Dograh's auto-injected MPS config with Talkar keys
        # Uses the OrganizationAIModelConfigurationV2 schema that Dograh expects.
        talkar_stack = tier_cfg.get("talkar_stack")
        if talkar_stack:
            existing_cfg = None
            try:
                existing_cfg = await dograh_client.get_org_config(
                    customer.dograh_org_id, "MODEL_CONFIGURATION_V2"
                )
            except Exception:
                existing_cfg = None
            model_config = build_talkar_stack_model_config(
                talkar_stack,
                existing_cfg=existing_cfg if isinstance(existing_cfg, dict) else None,
                default_voice_id=tier_cfg.get("default_voice_id"),
            )
        else:
            tts_provider = tier_cfg["tts_provider"]
            stt_provider = tier_cfg.get("stt_provider", "deepgram")
            llm_model = tier_cfg["llm_model"]

            # Build TTS config based on provider
            if tts_provider == "elevenlabs":
                tts_config = {
                    "provider": "elevenlabs",
                    "api_key": settings.TALKAR_ELEVENLABS_KEY or "",
                    "model": "eleven_flash_v2_5",
                    "voice": "21m00Tcm4TlvDq8ikWAM",  # Rachel voice (default)
                }
            elif tts_provider == "smallest_ai":
                tts_config = {
                    "provider": "smallest",
                    "api_key": settings.TALKAR_SMALLEST_AI_KEY or "",
                    "model": "lightning_v3.1_pro",
                    "voice": tier_cfg.get("default_voice_id", "mishka"),
                }
            else:  # deepgram
                tts_config = {
                    "provider": "deepgram",
                    "api_key": settings.TALKAR_DEEPGRAM_KEY or "",
                    "model": "aura-2-thalia-en",
                    "voice": "aura-2-thalia-en",
                }

            # Build STT config based on provider
            if stt_provider == "sarvam":
                stt_config = {
                    "provider": "sarvam",
                    "api_key": settings.TALKAR_SARVAM_KEY or "",
                    "model": "saaras:v4-legacy",
                    "start_speech_volume_threshold": -42.0,
                    "positive_speech_threshold": 0.65,
                    "min_speech_frames": 2,
                    "high_vad_sensitivity": False,
                    "mode": "transcribe",
                    "language": "unknown",
                }
            elif stt_provider in ("smallest", "smallest_ai"):
                stt_config = {
                    "provider": "smallest",
                    "api_key": settings.TALKAR_SMALLEST_AI_KEY or "",
                    "model": "pulse",
                }
            else:  # deepgram
                stt_config = {
                    "provider": "deepgram",
                    "api_key": settings.TALKAR_DEEPGRAM_KEY or "",
                    "model": "nova-3-general" if tts_provider == "elevenlabs" else "flux-general-multi",
                    "language": "multi",
                }

            # Build LLM config based on model
            if str(llm_model).startswith("sarvam"):
                llm_config = {
                    "provider": "sarvam",
                    "api_key": settings.TALKAR_SARVAM_KEY or "",
                    "model": llm_model,
                    "temperature": 0.3,
                }
            else:
                llm_config = {
                    "provider": "openai",
                    "api_key": settings.TALKAR_OPENAI_KEY or "",
                    "model": llm_model,
                }

            model_config = {
                "version": 2,
                "mode": "byok",
                "byok": {
                    "mode": "pipeline",
                    "pipeline": {
                        "llm": llm_config,
                        "tts": tts_config,
                        "stt": stt_config,
                    },
                },
            }
        await dograh_client.upsert_org_config(customer.dograh_org_id, "MODEL_CONFIGURATION_V2", model_config)

        # Step 2: Write TALKAR_ORG_TYPE = "customer" (controls sidebar filtering)
        await dograh_client.upsert_org_config(customer.dograh_org_id, "TALKAR_ORG_TYPE", "customer")

        # Step 3: Write CONCURRENT_CALL_LIMIT and WORKFLOW_TIMEOUT_SECONDS based on tier
        call_limit = tier_cfg["concurrent_call_limit"]
        form = customer.onboarding_form or {}
        is_custom_cap = False
        if form.get("concurrent_call_limit"):
            try:
                custom_limit = int(form["concurrent_call_limit"])
                if custom_limit > 0:
                    call_limit = min(call_limit, custom_limit)
                    is_custom_cap = True
            except (ValueError, TypeError):
                pass
        await dograh_client.upsert_org_config(customer.dograh_org_id, "CONCURRENT_CALL_LIMIT", {"value": call_limit, "is_custom_cap": is_custom_cap})
        await dograh_client.upsert_org_config(customer.dograh_org_id, "WORKFLOW_TIMEOUT_SECONDS", {"value": tier_cfg["max_call_duration_seconds"]})

        # Step 3b: Write CONCURRENCY_GROUP_ID so sub-orgs share master org's concurrency pool in Redis
        master_dograh_id = customer.dograh_org_id
        if customer.billing_org_id:
            master_cust_res = await db.execute(select(Customer).where(Customer.id == customer.billing_org_id))
            master_cust = master_cust_res.scalar_one_or_none()
            if master_cust and master_cust.dograh_org_id:
                master_dograh_id = master_cust.dograh_org_id
        await dograh_client.upsert_org_config(customer.dograh_org_id, "CONCURRENCY_GROUP_ID", {"value": master_dograh_id})

        # Step 4: Create wallet record in Talkar DB (balance = 0)
        if customer.billing_org_id is None:
            existing_wallet = await db.execute(select(Wallet).where(Wallet.customer_id == customer.id))
            if not existing_wallet.scalar_one_or_none():
                wallet = Wallet(customer_id=customer.id, balance_paise=0)
                db.add(wallet)

        # Step 5: Create Subscription record in Talkar DB (or update if exists)
        existing_sub_check = await db.execute(select(Subscription).where(Subscription.customer_id == customer.id))
        existing_sub = existing_sub_check.scalar_one_or_none()
        if not existing_sub:
            if customer.billing_org_id and master_sub and (not plan or plan == master_sub.plan):
                sub_plan = master_sub.plan
                sub_rate = master_sub.per_minute_rate_paise if master_sub.per_minute_rate_paise is not None else tier_cfg["per_minute_rate_paise"]
                sub_custom_cfg = master_sub.custom_config
                sub_custom_label = master_sub.custom_plan_label
            else:
                sub_plan = tier
                sub_rate = tier_cfg["per_minute_rate_paise"]
                sub_custom_cfg = master_sub.custom_config if (customer.billing_org_id and master_sub and master_sub.plan == "custom") else (sub.custom_config if sub and sub.plan == "custom" else None)
                sub_custom_label = master_sub.custom_plan_label if (customer.billing_org_id and master_sub and master_sub.plan == "custom") else (sub.custom_plan_label if sub and sub.plan == "custom" else None)

            subscription = Subscription(
                customer_id=customer.id,
                plan=sub_plan,
                status="active",
                per_minute_rate_paise=sub_rate,
                setup_fee_paid=True,
                start_date=datetime.date.today(),
                custom_config=sub_custom_cfg,
                custom_plan_label=sub_custom_label,
            )
            db.add(subscription)
        else:
            # Re-provisioning an existing customer (e.g. tier upgrade)
            if customer.billing_org_id and master_sub and (not plan or plan == master_sub.plan):
                existing_sub.plan = master_sub.plan
                existing_sub.per_minute_rate_paise = master_sub.per_minute_rate_paise
                existing_sub.custom_config = master_sub.custom_config
                existing_sub.custom_plan_label = master_sub.custom_plan_label
            elif customer.billing_org_id and master_sub and master_sub.plan == "custom" and tier == "custom":
                existing_sub.plan = "custom"
                existing_sub.per_minute_rate_paise = tier_cfg["per_minute_rate_paise"]
                existing_sub.custom_config = master_sub.custom_config
                existing_sub.custom_plan_label = master_sub.custom_plan_label
            elif existing_sub.plan != "custom" or tier != "custom":
                existing_sub.plan = tier
                existing_sub.per_minute_rate_paise = tier_cfg["per_minute_rate_paise"]

        # Step 5b: If this is a master org, cascade plan and per-minute rates to all sub-organization Subscription records
        if customer.billing_org_id is None:
            master_sub_record = existing_sub or subscription
            if master_sub_record:
                sub_orgs_res = await db.execute(select(Customer).where(Customer.billing_org_id == customer.id))
                sub_orgs = sub_orgs_res.scalars().all() if hasattr(sub_orgs_res, "scalars") else []
                for sub_org in sub_orgs:
                    sub_sub_res = await db.execute(select(Subscription).where(Subscription.customer_id == sub_org.id))
                    sub_sub = sub_sub_res.scalar_one_or_none() if hasattr(sub_sub_res, "scalar_one_or_none") else None
                    if sub_sub:
                        sub_sub.plan = master_sub_record.plan
                        sub_sub.per_minute_rate_paise = master_sub_record.per_minute_rate_paise
                        sub_sub.custom_config = master_sub_record.custom_config
                        sub_sub.custom_plan_label = master_sub_record.custom_plan_label

        # Record provisioning completion
        c_form = dict(customer.onboarding_form or {})
        c_form["provisioning_completed"] = True
        customer.onboarding_form = c_form
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(customer, "onboarding_form")

        await db.commit()

        logger.info(f"Provisioning successful for customer {customer_id}")
        await notification_service.notify_admin_customer_ready_for_build(customer_id)

    except Exception as e:
        logger.error(f"Provisioning failed for customer {customer_id}: {str(e)}")
        await db.rollback()
        await notification_service.notify_admin_provisioning_failed(customer_id, [], str(e))
        raise  # Re-raise so retry endpoint gets the error
    finally:
        if own_session:
            await session_cm.__aexit__(None, None, None)

