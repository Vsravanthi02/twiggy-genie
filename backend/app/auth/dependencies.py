"""Bearer-token authentication, usable from FastAPI routes and (later) from the MCP server.

`resolve_user_from_token` has no FastAPI dependency: the MCP server can call it with the token it
extracts from its own request and a database session. Identity comes only from a validated token; a
caller-supplied user id is never trusted. The database row, not the token, supplies the current profile.
"""
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth.tokens import TokenError, validate_access_token
from app.database import get_db
from app.models import User


class AuthenticationError(Exception):
    """The token is invalid or does not belong to an existing user."""


def resolve_user_from_token(db: Session, token: str) -> User:
    try:
        user_id = validate_access_token(token)
    except TokenError:
        raise AuthenticationError from None
    user = db.get(User, user_id)
    if user is None:
        raise AuthenticationError
    return user


_bearer = HTTPBearer(auto_error=False)  # we raise our own 401 (the default would be 403 for a missing header)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        return resolve_user_from_token(db, credentials.credentials)
    except AuthenticationError:
        raise unauthorized from None
