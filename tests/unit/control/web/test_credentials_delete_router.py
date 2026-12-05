"""``DELETE /credentials/{id}`` forwards whether to revoke the grant at the vendor.

Revoking is the default. A caller that knows another credential still relies
on the same vendor grant (Google revokes every scope of a grant together)
passes ``revoke=false``; the credential is deleted either way.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jentic_one.control.services.credentials.service import CredentialService
from jentic_one.control.web.deps import get_credential_service
from jentic_one.control.web.routers import credentials as credentials_router
from jentic_one.shared.auth.identity import Identity
from jentic_one.shared.web import deps as shared_deps

_IDENTITY = Identity(sub="usr_owner", permissions=["credentials:write"])


def _client(svc: Any) -> TestClient:
    app = FastAPI()
    app.include_router(credentials_router.router)
    app.dependency_overrides[get_credential_service] = lambda: svc
    app.dependency_overrides[shared_deps.resolve_identity] = lambda: _IDENTITY
    return TestClient(app)


@pytest.mark.parametrize(
    ("query", "revoke"),
    [("", True), ("?revoke=true", True), ("?revoke=false", False)],
)
def test_delete_forwards_revoke(query: str, revoke: bool) -> None:
    svc = AsyncMock(spec=CredentialService)

    response = _client(svc).delete(f"/credentials/cred_1{query}")

    assert response.status_code == 204
    svc.delete.assert_awaited_once_with("cred_1", identity=_IDENTITY, revoke=revoke)
