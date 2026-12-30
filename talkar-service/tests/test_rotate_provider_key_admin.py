import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from main import app
from routers.admin import get_current_admin


@pytest.mark.asyncio
async def test_admin_rotate_provider_key_requires_admin_and_forwards_env_key():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Unauthenticated -> 401/403
        unauth = await client.post(
            "/admin/rotate-provider-key",
            json={"provider": "openai", "use_env_key": True, "replace_all_for_provider": True, "dry_run": True},
        )
        assert unauth.status_code in (401, 403)

        # 2. Authenticated admin with env key
        mock_rotate = AsyncMock(
            return_value={
                "provider": "openai",
                "dry_run": True,
                "orgs_scanned": 5,
                "orgs_updated": 5,
                "workflows_updated": 2,
                "definitions_updated": 3,
                "slots_updated": 7,
                "slots_skipped_other_key": 0,
            }
        )
        app.dependency_overrides[get_current_admin] = lambda: SimpleNamespace(
            id=1, email="admin@talkar.in", role="superadmin"
        )
        try:
            with (
                patch("config.settings.TALKAR_OPENAI_KEY", "sk-env-secret-123"),
                patch("services.dograh_client.rotate_provider_key", mock_rotate),
            ):
                res = await client.post(
                    "/admin/rotate-provider-key",
                    json={
                        "provider": "openai",
                        "use_env_key": True,
                        "replace_all_for_provider": True,
                        "dry_run": True,
                    },
                )
            assert res.status_code == 200
            assert res.json()["slots_updated"] == 7
            mock_rotate.assert_awaited_once_with(
                provider="openai",
                new_api_key="sk-env-secret-123",
                old_api_key=None,
                replace_all_for_provider=True,
                dry_run=True,
            )

            # 3. Missing env key for use_env_key=True -> 400
            with patch("config.settings.TALKAR_DEEPGRAM_KEY", ""):
                missing_env = await client.post(
                    "/admin/rotate-provider-key",
                    json={
                        "provider": "deepgram",
                        "use_env_key": True,
                        "replace_all_for_provider": True,
                        "dry_run": True,
                    },
                )
            assert missing_env.status_code == 400
        finally:
            app.dependency_overrides.pop(get_current_admin, None)
