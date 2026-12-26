from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from redis.asyncio import Redis

from app.core.config import settings
from app.models.documents import GoogleConnection

READ_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
WRITE_SCOPE = "https://www.googleapis.com/auth/webmasters"
IDENTITY_SCOPES = ("openid", "email")
API_BASE = "https://www.googleapis.com/webmasters/v3"
INSPECTION_ENDPOINT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
TOKEN_INFO_ENDPOINT = "https://oauth2.googleapis.com/tokeninfo"
USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
SESSION_COOKIE = "seo_gsc_session"


class GoogleAPIError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(message)


def now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def configured() -> bool:
    return bool(settings.google_oauth_enabled and settings.google_client_id and
                settings.google_client_secret and settings.google_redirect_uri and
                settings.google_token_encryption_key)


def require_configured() -> None:
    if not configured():
        raise GoogleAPIError(503, "Google Search Console integration is not configured on the server.")


def _fernet() -> Fernet:
    require_configured()
    try:
        return Fernet(settings.google_token_encryption_key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise GoogleAPIError(503, "GOOGLE_TOKEN_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise GoogleAPIError(503, "Stored Google credentials could not be decrypted. Check the token encryption key.") from exc


def hash_state(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def create_session_cookie(user_id: str, expires_at: datetime | None = None) -> str:
    expiry = int((expires_at or now() + timedelta(days=30)).timestamp())
    payload = f"{user_id}.{expiry}"
    signature = hmac.new(settings.app_secret_key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def session_user_id(cookie: str | None) -> str | None:
    if not cookie:
        return None
    try:
        user_id, expiry, supplied = cookie.split(".", 2)
        payload = f"{user_id}.{expiry}"
        expected = hmac.new(settings.app_secret_key.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected) or int(expiry) <= int(time.time()):
            return None
        return user_id
    except (ValueError, TypeError):
        return None


def authorization_uri(state: str, scopes: list[str], login_hint: str | None = None) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join([*IDENTITY_SCOPES, *scopes]),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "state": state,
        # offline access is required for server-side refresh. Consent is
        # intentionally requested so Google can issue a refresh_token even
        # when the account authorized this client previously.
        "prompt": "consent select_account",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)


async def exchange_code(code: str) -> dict[str, Any]:
    require_configured()
    async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
        response = await client.post(TOKEN_ENDPOINT, data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.google_redirect_uri,
            "grant_type": "authorization_code",
        })
    if response.status_code >= 400:
        # Keep the detailed response in the server log, but return a stable,
        # actionable message to the browser. Google commonly returns
        # invalid_grant here when the redirect URI or client credentials do
        # not match the authorization request.
        try:
            error_data = response.json()
        except ValueError:
            error_data = {}
        reason = error_data.get("error") or "unknown_error"
        description = error_data.get("error_description") or ""
        raise GoogleAPIError(response.status_code,
                             f"Google authorization could not be completed ({reason}). {description}".strip())
    try:
        data = response.json()
    except ValueError as exc:
        raise GoogleAPIError(502, "Google returned an invalid authorization response.") from exc
    if not data.get("access_token"):
        raise GoogleAPIError(502, "Google did not return an access token.")
    return data


async def verify_identity_token(id_token: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
        response = await client.get(TOKEN_INFO_ENDPOINT, params={"id_token": id_token})
    if response.status_code != 200:
        raise GoogleAPIError(401, "Google identity verification failed.")
    data = response.json()
    if data.get("aud") != settings.google_client_id or data.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise GoogleAPIError(401, "Google identity response did not match this application.")
    try:
        if int(data.get("exp", "0")) <= int(time.time()):
            raise GoogleAPIError(401, "Google identity response has expired.")
    except ValueError as exc:
        raise GoogleAPIError(401, "Google identity response is invalid.") from exc
    email_verified = data.get("email_verified", False)
    if str(email_verified).lower() != "true" or not data.get("sub") or not data.get("email"):
        raise GoogleAPIError(401, "Google did not provide a verified account identity.")
    return data


async def verify_userinfo(access_token_value: str) -> dict[str, Any]:
    """Fallback identity lookup for providers/configurations omitting id_token."""
    async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
        response = await client.get(USERINFO_ENDPOINT,
                                    headers={"Authorization": f"Bearer {access_token_value}"})
    if response.status_code != 200:
        raise GoogleAPIError(401, "Google identity verification failed.")
    data = response.json()
    if str(data.get("email_verified", False)).lower() != "true" or not data.get("sub") or not data.get("email"):
        raise GoogleAPIError(401, "Google did not provide a verified account identity.")
    return data


async def refresh_connection(connection: GoogleConnection) -> str:
    if not connection.refresh_token_encrypted:
        connection.status = "reconnect_required"
        connection.last_error = "Google did not provide a refresh token. Reconnect this account."
        connection.updated_at = now()
        await connection.save()
        raise GoogleAPIError(401, connection.last_error)
    refresh_token = decrypt_token(connection.refresh_token_encrypted)
    async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
        response = await client.post(TOKEN_ENDPOINT, data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
    if response.status_code >= 400:
        connection.status = "reconnect_required"
        connection.last_error = "Google authorization expired or was revoked. Reconnect this account."
        connection.updated_at = now()
        await connection.save()
        raise GoogleAPIError(401, connection.last_error)
    data = response.json()
    access_token = data.get("access_token")
    if not access_token:
        raise GoogleAPIError(502, "Google did not return a refreshed access token.")
    connection.access_token_encrypted = encrypt_token(access_token)
    connection.expires_at = now() + timedelta(seconds=int(data.get("expires_in", 3600)))
    connection.status = "connected"
    connection.last_error = None
    connection.updated_at = now()
    await connection.save()
    return access_token


async def access_token(connection: GoogleConnection) -> str:
    require_configured()
    if connection.status != "connected":
        raise GoogleAPIError(401, connection.last_error or "Reconnect this Google account.")
    expires_at = as_utc(connection.expires_at)
    if not expires_at or expires_at <= now() + timedelta(seconds=60):
        return await refresh_connection(connection)
    return decrypt_token(connection.access_token_encrypted)


async def _inspection_slot(site_url: str):
    """Share a conservative per-property inspection throttle across API and Celery processes."""
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    site_hash = hashlib.sha256(site_url.encode()).hexdigest()
    lock_key = "gsc:url-inspection:" + site_hash
    token = secrets.token_hex(16)
    try:
        while not await redis.set(lock_key, token, nx=True, px=30000):
            await asyncio.sleep(0.1)
        day_key = f"gsc:url-inspection:quota:{site_hash}:{now().date().isoformat()}"
        used = await redis.incr(day_key)
        if used == 1:
            await redis.expire(day_key, 90000)
        if used > max(1, settings.google_inspection_daily_limit):
            await redis.decr(day_key)
            await _release_slot(redis, lock_key, token)
            raise GoogleAPIError(429, "The configured daily URL Inspection quota has been reached. Try again after the quota window resets.")
        await asyncio.sleep(max(0, settings.google_inspection_min_interval_ms) / 1000)
    except GoogleAPIError:
        await redis.aclose()
        raise
    except Exception as exc:
        await redis.aclose()
        raise GoogleAPIError(503, "Search Console inspection is temporarily unavailable because its shared quota guard could not be reached.") from exc
    return redis, lock_key, token


async def _release_slot(redis: Redis, key: str, token: str):
    try:
        await redis.eval("if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end", 1, key, token)
    finally:
        await redis.aclose()


async def google_request(connection: GoogleConnection, method: str, url: str,
                         *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None,
                         inspection_site: str | None = None) -> dict[str, Any]:
    token = await access_token(connection)
    slot = await _inspection_slot(inspection_site) if inspection_site else None
    try:
        async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
            response = await client.request(method, url, params=params, json=body,
                                            headers={"Authorization": f"Bearer {token}"})
            if response.status_code == 401:
                token = await refresh_connection(connection)
                response = await client.request(method, url, params=params, json=body,
                                                headers={"Authorization": f"Bearer {token}"})
        if response.status_code >= 400:
            if response.status_code == 401:
                connection.status = "reconnect_required"
                connection.last_error = "Google authorization was revoked. Reconnect this account."
                connection.updated_at = now()
                await connection.save()
            try:
                error_data = response.json().get("error", {})
                reason = " ".join(str(item.get("reason", "")) for item in error_data.get("errors", []))
                message = str(error_data.get("message", ""))
            except (ValueError, AttributeError):
                reason, message = "", ""
            if response.status_code in {403, 429} and ("quota" in reason.lower() or response.status_code == 429):
                raise GoogleAPIError(429, "Google Search Console quota was reached. Try again later.")
            if response.status_code == 403:
                raise GoogleAPIError(403, "Google denied this action. Check the account's Search Console property permissions and granted scopes.")
            if response.status_code == 404:
                raise GoogleAPIError(404, "Google could not find that Search Console property or resource.")
            if response.status_code == 401:
                raise GoogleAPIError(401, "Google authorization expired or was revoked. Reconnect this account.")
            raise GoogleAPIError(response.status_code, message[:250] if message else "Google Search Console request failed.")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GoogleAPIError(502, "Google returned an invalid Search Console response.") from exc
    finally:
        if slot:
            await _release_slot(*slot)


async def revoke_connection(connection: GoogleConnection) -> None:
    tokens = [connection.refresh_token_encrypted, connection.access_token_encrypted]
    token = next((decrypt_token(item) for item in tokens if item), None)
    if token:
        async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False) as client:
            await client.post(REVOKE_ENDPOINT, data={"token": token})


def encode_site(site_url: str) -> str:
    return quote(site_url, safe="")


def site_api_url(site_url: str, resource: str = "") -> str:
    path = f"/sites/{encode_site(site_url)}"
    if resource:
        path += "/" + resource
    return API_BASE + path


def normalize_google_error(exc: Exception) -> tuple[int, str]:
    if isinstance(exc, GoogleAPIError):
        return exc.status_code, str(exc)
    return 502, "Search Console could not complete the request. Please retry later."
