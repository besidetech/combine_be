"""Selectable Keycloak/temporary local login; DB membership checks stay active."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hmac

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from starlette.concurrency import run_in_threadpool

from .config import settings

bearer = HTTPBearer(auto_error=False)
LOCAL_SUBJECT = "combine-local-admin"
LOCAL_ISSUER = "combine-local"
LOCAL_AUDIENCE = "combine-api"
LOCAL_SESSION_SECONDS = 8 * 60 * 60


def local_login(username: str, password: str) -> dict:
    if settings.auth_mode != "local":
        raise HTTPException(404, "Accesso locale disabilitato")
    valid_username = hmac.compare_digest(username.encode(), b"admin")
    valid_password = hmac.compare_digest(password.encode(), b"admin")
    if not (valid_username and valid_password):
        raise HTTPException(401, "Credenziali non valide")
    now = datetime.now(timezone.utc)
    token = jwt.encode({"sub": LOCAL_SUBJECT, "iss": LOCAL_ISSUER,
                        "aud": LOCAL_AUDIENCE, "iat": now,
                        "exp": now + timedelta(seconds=LOCAL_SESSION_SECONDS)},
                       settings.local_auth_secret.get_secret_value(), algorithm="HS256")
    return {"access_token": token, "token_type": "bearer",
            "expires_in": LOCAL_SESSION_SECONDS, "provider": "local"}


def decode_local(token: str) -> "User":
    try:
        claims = jwt.decode(token, settings.local_auth_secret.get_secret_value(),
                            algorithms=["HS256"], issuer=LOCAL_ISSUER, audience=LOCAL_AUDIENCE,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        if claims["sub"] != LOCAL_SUBJECT:
            raise jwt.InvalidTokenError("Utente locale non valido")
        return User(LOCAL_SUBJECT, "admin", frozenset({"admin"}))
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(401, "Token non valido o scaduto",
                            headers={"WWW-Authenticate": "Bearer"}) from exc


@dataclass(frozen=True)
class User:
    sub: str
    username: str
    roles: frozenset[str] = frozenset()


@lru_cache
def jwks_client():
    return jwt.PyJWKClient(f"{settings.issuer}/protocol/openid-connect/certs", cache_keys=True, lifespan=300, timeout=10)


def decode(token: str) -> User:
    try:
        key = jwks_client().get_signing_key_from_jwt(token)
        claims = jwt.decode(token,key.key,algorithms=["RS256"],issuer=settings.issuer,
                            options={"verify_aud":False,"require":["exp","iat","iss","sub"]})
        # Electro's existing public frontend tokens need not contain electro-api
        # in aud. Bind them to the existing issuing client via azp instead.
        if claims.get("azp") not in {settings.keycloak_client_id,settings.keycloak_frontend_client_id}:
            raise jwt.InvalidTokenError("Client non consentito")
        roles = set(claims.get("realm_access",{}).get("roles",[]))
        roles.update(claims.get("resource_access",{}).get(settings.keycloak_client_id,{}).get("roles",[]))
        return User(claims["sub"],claims.get("preferred_username",claims["sub"]),frozenset(roles))
    except jwt.PyJWKClientConnectionError as exc:
        raise HTTPException(503,"Servizio di autenticazione non raggiungibile") from exc
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise HTTPException(401,"Token non valido o scaduto",headers={"WWW-Authenticate":"Bearer"}) from exc


async def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> User:
    if credentials is None:
        raise HTTPException(401,"Autenticazione richiesta",headers={"WWW-Authenticate":"Bearer"})
    if settings.auth_mode == "local":
        return decode_local(credentials.credentials)
    return await run_in_threadpool(decode,credentials.credentials)
