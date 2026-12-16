import os
from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from starlette.concurrency import run_in_threadpool

bearer_scheme = HTTPBearer(auto_error=False)


@lru_cache(maxsize=1)
def _configured_jwks_client() -> PyJWKClient | None:
    jwks_url = os.getenv("CLERK_JWKS_URL", "").strip()
    return PyJWKClient(jwks_url, cache_keys=True) if jwks_url else None


def _authorized_parties() -> set[str]:
    return {
        origin.strip().rstrip("/")
        for origin in os.getenv("CLERK_AUTHORIZED_PARTIES", "").split(",")
        if origin.strip()
    }


def verify_clerk_token(
    token: str,
    *,
    jwks_client: PyJWKClient | None = None,
    issuer: str | None = None,
    authorized_parties: set[str] | None = None,
) -> str:
    configured_client = jwks_client or _configured_jwks_client()
    configured_issuer = issuer or os.getenv("CLERK_ISSUER", "").strip()
    allowed_parties = authorized_parties if authorized_parties is not None else _authorized_parties()
    if not configured_client or not configured_issuer or not allowed_parties:
        raise HTTPException(status_code=503, detail="Authentication is not configured on the backend.")

    try:
        signing_key = configured_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=configured_issuer,
            options={"require": ["exp", "iat", "iss", "sub", "azp"]},
            leeway=5,
        )
    except jwt.PyJWKClientConnectionError as error:
        raise HTTPException(
            status_code=503,
            detail="The authentication verification service is unavailable.",
        ) from error
    except (jwt.PyJWTError, jwt.PyJWKClientError) as error:
        raise HTTPException(status_code=401, detail="The session token is invalid or expired.") from error

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(status_code=401, detail="The session token has no user identity.")
    if claims.get("azp") not in allowed_parties:
        raise HTTPException(status_code=401, detail="The session token is not authorized for this application.")
    return subject


async def require_authenticated_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="A valid sign-in is required.")
    return await run_in_threadpool(verify_clerk_token, credentials.credentials)
