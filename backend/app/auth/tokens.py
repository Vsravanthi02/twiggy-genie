"""JWT access tokens (HS256 only). Reusable by the REST API and, later, the MCP server.

Claims: sub (user id as a string), type ("access"), iat, exp, iss, aud, jti. Nothing about the user's
profile goes into the token: the database stays the source of truth for diet, allergens and budget.
There is no token blacklist or persistence.
"""
import re
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from app.config import get_jwt_algorithm, get_jwt_audience, get_jwt_issuer, get_jwt_secret

TOKEN_TYPE = "access"
REQUIRED_CLAIMS = ["sub", "type", "iat", "exp", "iss", "aud", "jti"]
_USER_ID = re.compile(r"[1-9][0-9]{0,9}")  # positive integer, no leading zeros or signs
_MAX_USER_ID = 2**31 - 1


class TokenError(Exception):
    """The token is missing, malformed, expired, forged or otherwise unacceptable."""


def create_access_token(user_id: int, token_lifetime: timedelta) -> str:
    if not isinstance(user_id, int) or isinstance(user_id, bool) or not 0 < user_id <= _MAX_USER_ID:
        raise ValueError("user_id must be a positive integer.")
    if token_lifetime <= timedelta(0):
        raise ValueError("token_lifetime must be positive.")
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "type": TOKEN_TYPE,
        "iat": now,
        "exp": now + token_lifetime,
        "iss": get_jwt_issuer(),
        "aud": get_jwt_audience(),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, get_jwt_secret(), algorithm=get_jwt_algorithm())


def decode_access_token(token: str) -> dict:
    """Verify signature, expiry, issuer, audience, required claims and type; return the claims."""
    if not isinstance(token, str) or not token:
        raise TokenError("Missing token.")
    try:
        claims = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[get_jwt_algorithm()],  # explicit allow-list: blocks "none" and algorithm substitution
            audience=get_jwt_audience(),
            issuer=get_jwt_issuer(),
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.PyJWTError:
        raise TokenError("Invalid token.") from None
    if claims.get("type") != TOKEN_TYPE:
        raise TokenError("Invalid token.")
    return claims


def validate_access_token(token: str) -> int:
    """Return the user id inside a valid access token, or raise TokenError."""
    sub = decode_access_token(token).get("sub")
    if not isinstance(sub, str) or not _USER_ID.fullmatch(sub) or int(sub) > _MAX_USER_ID:
        raise TokenError("Invalid token.")
    return int(sub)
