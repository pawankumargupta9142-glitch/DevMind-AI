from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
import jwt

from app.core.config import get_settings
from app.services.github_service import GitHubConfigurationError


def _fernet() -> Fernet:
    key = get_settings().github_token_encryption_key
    if key is None:
        raise GitHubConfigurationError(
            "GitHub token encryption is not configured. Set "
            "GITHUB_TOKEN_ENCRYPTION_KEY."
        )
    try:
        return Fernet(key.get_secret_value().encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise GitHubConfigurationError(
            "GITHUB_TOKEN_ENCRYPTION_KEY must be a valid Fernet key."
        ) from exc


def encrypt_github_token(token: str) -> str:
    return _fernet().encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_github_token(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise GitHubConfigurationError(
            "Stored GitHub credentials cannot be decrypted; reconnect GitHub."
        ) from exc


def _jwt_signing_secret() -> str:
    settings = get_settings()
    if not settings.jwt_secret_key_is_explicit:
        raise GitHubConfigurationError(
            "GitHub OAuth requires JWT_SECRET_KEY to be explicitly configured "
            "and kept consistent across application instances."
        )
    return settings.jwt_secret_key.get_secret_value()


def create_github_oauth_state(user_id: UUID) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user_id),
            "purpose": "github_oauth",
            "jti": secrets.token_urlsafe(24),
            "iat": now,
            "exp": now + timedelta(minutes=10),
            "iss": "devmind-ai",
        },
        _jwt_signing_secret(),
        algorithm="HS256",
    )


def github_oauth_state_diagnostics(state: str) -> dict[str, object]:
    segments = state.split(".")
    return {
        "state_length": len(state),
        "segment_lengths": tuple(len(segment) for segment in segments),
        "state_fingerprint": hashlib.sha256(state.encode("utf-8")).hexdigest()[:16],
    }


def validate_github_oauth_state(state: str) -> UUID:
    user_id, _, _ = github_oauth_state_claims(state)
    return user_id


def github_oauth_state_claims(state: str) -> tuple[UUID, str, datetime]:
    payload = jwt.decode(
        state,
        _jwt_signing_secret(),
        algorithms=["HS256"],
        issuer="devmind-ai",
        options={"require": ["exp", "iat", "sub", "iss", "purpose", "jti"]},
    )
    if payload.get("purpose") != "github_oauth":
        raise jwt.InvalidTokenError("Invalid OAuth state purpose")
    subject = payload.get("sub")
    if not isinstance(subject, str):
        raise jwt.InvalidTokenError("Invalid OAuth state subject")
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        raise jwt.InvalidTokenError("Invalid OAuth state identifier")
    expires_at = payload.get("exp")
    if not isinstance(expires_at, (int, float)):
        raise jwt.InvalidTokenError("Invalid OAuth state expiration")
    return UUID(subject), jti, datetime.fromtimestamp(expires_at, timezone.utc)


def hash_oauth_value(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
