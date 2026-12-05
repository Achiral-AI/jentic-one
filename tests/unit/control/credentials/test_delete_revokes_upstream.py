"""Deleting an OAuth credential revokes its grant at the vendor (RFC 7009).

A credential whose ``client_options`` name a ``revocation_url`` has its
refresh token (or, without one, its access token) revoked there before the
row is deleted. Revocation is best-effort: a vendor that refuses or cannot be
reached is logged and the credential is deleted all the same. Real SQLite
control DB; the vendor is faked at the IdP transport seam.
"""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from jentic_one.control.core.schema import ControlBase, Credential
from jentic_one.control.repos.credential_repo import CredentialRepository
from jentic_one.control.repos.oauth_client_credential_repo import OAuthClientCredentialRepository
from jentic_one.control.repos.oauth_token_repo import OAuthTokenRepository
from jentic_one.control.services.credentials.schemas.oauth_client_options import (
    OAuthClientOptions,
)
from jentic_one.control.services.credentials.service import CredentialService
from jentic_one.shared.auth.identity import Identity
from jentic_one.shared.config import (
    AppConfig,
    CredentialsConfig,
    DatabaseConfig,
    DatabasesConfig,
    EncryptionConfig,
    EncryptionKey,
)
from jentic_one.shared.context import Context
from jentic_one.shared.models.credentials import StoredCredentialType

_CRED_ID = "cred_revoke_on_delete"
_USER = Identity(sub="usr_owner", permissions=["credentials:read", "credentials:write"])
_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_KEY_MATERIAL = base64.b64encode(os.urandom(32)).decode()


@contextmanager
def vendor(reply: httpx.Response | BaseException) -> Iterator[list[httpx.Request]]:
    """Fake the vendor at the IdP transport seam; yields the requests sent to it."""
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    with patch(
        "jentic_one.shared.http.idp_client.build_always_pinned_transport",
        return_value=httpx.MockTransport(respond),
    ):
        yield requests


@pytest.fixture()
async def ctx() -> AsyncGenerator[Context, None]:
    config = AppConfig(
        databases=DatabasesConfig(
            registry=DatabaseConfig(backend="sqlite", path=":memory:"),
            admin=DatabaseConfig(backend="sqlite", path=":memory:"),
            control=DatabaseConfig(backend="sqlite", path=":memory:"),
        ),
        credentials=CredentialsConfig(
            encryption=EncryptionConfig(
                active_id="v1",
                entries=[EncryptionKey(id="v1", material=SecretStr(_KEY_MATERIAL))],
            ),
        ),
    )
    context = Context(config, allowed_dbs={"control"})
    await context.control_db.connect()
    async with context.control_db.engine.begin() as conn:
        await conn.run_sync(ControlBase.metadata.create_all)
    try:
        yield context
    finally:
        await context.control_db.close()


async def _seed(
    ctx: Context,
    *,
    client_options: dict[str, object] | None,
    refresh_token: str | None = "refresh-1",
    token_auth_method: str = "client_secret_post",
) -> None:
    encryption = ctx.encryption
    async with ctx.control_db.transaction() as session:
        session.add(
            Credential(
                id=_CRED_ID,
                type=StoredCredentialType.OAUTH2_AUTHORIZATION_CODE,
                name="Gmail",
                api_vendor="googleapis-com",
                api_name="gmail",
                api_version="v1",
                provider="direct_oauth2",
                created_by=_USER.sub,
            )
        )
        await session.flush()
        options = dict(client_options or {})
        if client_options is not None:
            options["token_auth_method"] = token_auth_method
        await OAuthClientCredentialRepository.create(
            session,
            credential_id=_CRED_ID,
            token_url="https://oauth2.googleapis.com/token",
            client_id="client-1",
            encrypted_client_secret=encryption.encrypt("secret-1"),
            authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
            scope=None,
            client_options=options or None,
            created_by=_USER.sub,
        )
        await OAuthTokenRepository.create(
            session,
            credential_id=_CRED_ID,
            encrypted_access_token=encryption.encrypt("access-1"),
            encrypted_refresh_token=(
                encryption.encrypt(refresh_token) if refresh_token is not None else None
            ),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            created_by=_USER.sub,
        )


async def _exists(ctx: Context) -> bool:
    async with ctx.control_db.session() as session:
        return await CredentialRepository.get_by_id(session, _CRED_ID) is not None


async def test_revokes_the_refresh_token_before_deleting(ctx: Context) -> None:
    await _seed(ctx, client_options={"revocation_url": _REVOKE_URL})

    with vendor(httpx.Response(200)) as requests:
        await CredentialService(ctx).delete(_CRED_ID, identity=_USER)

    assert len(requests) == 1
    assert str(requests[0].url) == _REVOKE_URL
    assert parse_qs(requests[0].content.decode()) == {
        "token": ["refresh-1"],
        "token_type_hint": ["refresh_token"],
        "client_id": ["client-1"],
        "client_secret": ["secret-1"],
    }
    assert not await _exists(ctx)


async def test_revokes_the_access_token_when_there_is_no_refresh_token(ctx: Context) -> None:
    await _seed(
        ctx,
        client_options={"revocation_url": _REVOKE_URL},
        refresh_token=None,
        token_auth_method="client_secret_basic",
    )

    with vendor(httpx.Response(200)) as requests:
        await CredentialService(ctx).delete(_CRED_ID, identity=_USER)

    assert parse_qs(requests[0].content.decode()) == {
        "token": ["access-1"],
        "token_type_hint": ["access_token"],
    }
    expected = base64.b64encode(b"client-1:secret-1").decode()
    assert requests[0].headers["authorization"] == f"Basic {expected}"
    assert not await _exists(ctx)


@pytest.mark.parametrize(
    "reply",
    [httpx.Response(400, json={"error": "invalid_token"}), httpx.ConnectError("down")],
)
async def test_deletes_even_when_the_vendor_refuses_or_is_down(
    ctx: Context, reply: httpx.Response | BaseException
) -> None:
    await _seed(ctx, client_options={"revocation_url": _REVOKE_URL})

    with (
        vendor(reply),
        patch("jentic_one.control.services.credentials.revocation.logger") as log,
    ):
        await CredentialService(ctx).delete(_CRED_ID, identity=_USER)

    assert not await _exists(ctx)
    events = [call.args[0] for call in log.warning.call_args_list]
    assert "credential_upstream_revoke_failed" in events


async def test_deletes_without_revoking_when_asked_not_to(ctx: Context) -> None:
    """Another credential still relies on the grant, so only this row goes."""
    await _seed(ctx, client_options={"revocation_url": _REVOKE_URL})

    with vendor(httpx.Response(200)) as requests:
        await CredentialService(ctx).delete(_CRED_ID, identity=_USER, revoke=False)

    assert requests == []
    assert not await _exists(ctx)


async def test_calls_no_one_without_a_revocation_url(ctx: Context) -> None:
    await _seed(ctx, client_options=None)

    with vendor(httpx.Response(200)) as requests:
        await CredentialService(ctx).delete(_CRED_ID, identity=_USER)

    assert requests == []
    assert not await _exists(ctx)


def test_revocation_url_must_be_https() -> None:
    assert OAuthClientOptions(revocation_url=_REVOKE_URL).revocation_url == _REVOKE_URL
    with pytest.raises(ValidationError):
        OAuthClientOptions(revocation_url="http://oauth2.googleapis.com/revoke")
