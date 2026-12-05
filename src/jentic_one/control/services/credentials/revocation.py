"""Revoke an OAuth grant at the vendor when its credential is deleted (RFC 7009).

A credential's ``client_options.revocation_url`` names the vendor's revocation
endpoint. Deleting the credential sends its refresh token there (revoking a
refresh token also ends the access tokens minted from it at vendors such as
Google), or its access token when it has no refresh token. Revocation is
best-effort: a vendor that refuses or cannot be reached is logged, and the
credential is deleted all the same.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

import structlog

from jentic_one.control.core.schema.oauth_client_credentials import OAuthClientCredential
from jentic_one.control.core.schema.oauth_tokens import OAuthToken
from jentic_one.control.services.credentials.schemas.oauth_client_options import (
    OAuthClientOptions,
)
from jentic_one.shared.config import resolved_control_egress
from jentic_one.shared.context import Context
from jentic_one.shared.http.idp_client import IdpTransportError, idp_request

logger = structlog.get_logger()


@dataclass(frozen=True)
class RevocationRequest:
    """What one RFC 7009 revocation call sends. Holds secrets: never log it."""

    url: str
    token: str
    token_type_hint: str
    client_id: str
    client_secret: str
    basic_auth: bool


def revocation_request(
    ctx: Context, client: OAuthClientCredential | None, token: OAuthToken | None
) -> RevocationRequest | None:
    """The revocation call for a credential's client and grant, or ``None``."""
    if client is None or not client.client_options:
        return None
    options = OAuthClientOptions.from_stored(client.client_options)
    if options.revocation_url is None:
        return None
    if token is None or token.revoked_at is not None:
        return None
    encryption = ctx.encryption
    refresh = (
        encryption.decrypt(token.encrypted_refresh_token) if token.encrypted_refresh_token else ""
    )
    plaintext, hint = (refresh, "refresh_token") if refresh else ("", "access_token")
    if not plaintext and token.encrypted_access_token:
        plaintext = encryption.decrypt(token.encrypted_access_token)
    if not plaintext:
        return None
    secret = (
        encryption.decrypt(client.encrypted_client_secret) if client.encrypted_client_secret else ""
    )
    return RevocationRequest(
        url=options.revocation_url,
        token=plaintext,
        token_type_hint=hint,
        client_id=client.client_id,
        client_secret=secret,
        basic_auth=options.token_auth_method == "client_secret_basic",
    )


async def revoke_upstream(ctx: Context, credential_id: str, request: RevocationRequest) -> bool:
    """Send *request*; return whether the vendor confirmed it. Never raises."""
    payload = {"token": request.token, "token_type_hint": request.token_type_hint}
    headers: dict[str, str] = {}
    if request.basic_auth and request.client_secret:
        raw = f"{request.client_id}:{request.client_secret}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    elif request.client_id:
        payload["client_id"] = request.client_id
        if request.client_secret:
            payload["client_secret"] = request.client_secret
    try:
        response = await idp_request(
            "POST",
            request.url,
            egress=resolved_control_egress(ctx.config),
            data=payload,
            headers=headers,
        )
    except IdpTransportError as exc:
        logger.warning(
            "credential_upstream_revoke_failed",
            credential_id=credential_id,
            reason=exc.kind,
        )
        return False
    if response.status_code != 200:
        logger.warning(
            "credential_upstream_revoke_failed",
            credential_id=credential_id,
            status=response.status_code,
        )
        return False
    logger.info("credential_upstream_revoked", credential_id=credential_id)
    return True
