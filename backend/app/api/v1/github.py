from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets
from typing import Annotated, Any
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.github_security import (
    create_github_oauth_state,
    decrypt_github_token,
    encrypt_github_token,
    github_oauth_state_claims,
    github_oauth_state_diagnostics,
    hash_oauth_value,
)
from app.dependencies.ai import AIServiceDependency
from app.dependencies.auth import get_current_user
from app.models.code_fix_preview import CodeFixPreview
from app.models.code_fix_approval_attempt import CodeFixApprovalAttempt
from app.models.github_connection import GitHubConnection
from app.models.github_oauth_transaction import GitHubOAuthTransaction
from app.models.repository import Repository
from app.models.user import User
from app.schemas.github import (
    GitHubConnectResponse,
    GitHubDisconnectResponse,
    GitHubConnectionStatusResponse,
    GitHubOAuthExchangeRequest,
    GitHubOAuthExchangeResponse,
    RepositoryFileResponse,
    RepositoryResponse,
    RepositoryTreeResponse,
)
from app.schemas.code_fix import (
    CodeDiffPreviewResponse,
    CodeFixApprovalRequest,
    CodeFixApprovalResponse,
    CodeFixReconciliationResponse,
    CodeFixRequest,
    CodeFixResponse,
)
from app.schemas.repository_analysis import (
    RepositoryAnalysisRequest,
    RepositoryAnalysisResponse,
)
from app.services.ai_service import (
    AIConfigurationError,
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    AIRateLimitError,
    AIServiceError,
)
from app.services.github_service import (
    GitHubConfigurationError,
    GitHubConflictError,
    GitHubFileError,
    GitHubInvalidTokenError,
    GitHubInvalidPathError,
    GitHubOAuthError,
    GitHubPermissionError,
    GitHubRateLimitError,
    GitHubResourceNotFoundError,
    GitHubResponseError,
    GitHubService,
    GitHubServiceError,
    GitHubSettings,
    GitHubUnavailableError,
    GitHubUnsupportedFileError,
    OAuthToken,
    SUPPORTED_EXTENSIONS,
)
from app.services.repository_analyzer import (
    MAX_ANALYSIS_CONTEXT_BYTES,
    MAX_ANALYSIS_FILE_BYTES,
    MAX_ANALYSIS_STRUCTURE_BYTES,
    MAX_ANALYSIS_STRUCTURE_PATHS,
    RepositoryAnalyzer,
)
from app.services.code_fixer import (
    CodeFixer,
    CodeFixSuggestion,
    CodeFixRequestTooLargeError,
    MAX_CODE_FIX_CONTEXT_FILE_BYTES,
    MAX_CODE_FIX_FILE_BYTES,
    resolve_related_source_context,
)
from app.services.code_diff import generate_code_diff

github_router = APIRouter(prefix="/api/v1/github", tags=["github"])
repositories_router = APIRouter(prefix="/api/v1/repositories", tags=["repositories"])

SessionDependency = Annotated[AsyncSession, Depends(get_db)]
CurrentUserDependency = Annotated[User, Depends(get_current_user)]
logger = logging.getLogger(__name__)
CODE_FIX_PREVIEW_TTL = timedelta(minutes=30)
CODE_FIX_APPROVAL_LEASE = timedelta(minutes=2)
GITHUB_OAUTH_STATE_PURPOSE = "github_oauth"
GITHUB_OAUTH_HANDOFF_TTL = timedelta(minutes=2)


def get_github_service() -> GitHubService:
    settings = get_settings()
    return GitHubService(
        GitHubSettings(
            client_id=settings.github_client_id,
            client_secret=(
                settings.github_client_secret.get_secret_value()
                if settings.github_client_secret
                else None
            ),
            redirect_uri=settings.github_redirect_uri,
            api_base_url=settings.github_api_base_url,
            timeout_seconds=settings.github_timeout_seconds,
        )
    )


GitHubServiceDependency = Annotated[GitHubService, Depends(get_github_service)]


def _raise_github_http_error(error: GitHubServiceError) -> None:
    if isinstance(error, GitHubConfigurationError):
        raise HTTPException(
            status_code=503,
            detail=str(error),
        ) from error
    if isinstance(error, GitHubInvalidTokenError):
        raise HTTPException(
            status_code=401,
            detail="GitHub authorization is invalid; reconnect your account",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error
    if isinstance(error, GitHubPermissionError):
        raise HTTPException(
            status_code=403,
            detail="GitHub denied this operation; check repository write permissions",
        ) from error
    if isinstance(error, GitHubRateLimitError):
        raise HTTPException(
            status_code=429,
            detail="GitHub API rate limit was reached",
            headers={"Retry-After": "60"},
        ) from error
    if isinstance(error, GitHubResourceNotFoundError):
        raise HTTPException(status_code=404, detail="GitHub resource not found") from error
    if isinstance(error, GitHubInvalidPathError):
        raise HTTPException(status_code=400, detail=str(error)) from error
    if isinstance(error, GitHubUnsupportedFileError):
        raise HTTPException(status_code=415, detail=str(error)) from error
    if isinstance(error, GitHubFileError):
        raise HTTPException(status_code=413, detail=str(error)) from error
    if isinstance(error, GitHubOAuthError):
        raise HTTPException(status_code=400, detail=str(error)) from error
    if isinstance(error, GitHubUnavailableError):
        raise HTTPException(status_code=503, detail=str(error)) from error
    if isinstance(error, GitHubResponseError):
        raise HTTPException(status_code=502, detail=str(error)) from error
    raise error


def _raise_ai_http_error(error: Exception) -> None:
    if isinstance(error, AIConfigurationError):
        raise HTTPException(status_code=503, detail=str(error)) from error
    if isinstance(error, AIProviderTimeoutError):
        raise HTTPException(status_code=504, detail=str(error)) from error
    if isinstance(error, AIRateLimitError):
        raise HTTPException(
            status_code=429,
            detail=str(error),
            headers={"Retry-After": "30"},
        ) from error
    if isinstance(error, AIProviderUnavailableError):
        raise HTTPException(status_code=503, detail=str(error)) from error
    if isinstance(error, AIProviderResponseError):
        raise HTTPException(status_code=502, detail=str(error)) from error
    raise error


async def _get_connection(
    session: AsyncSession,
    user: User,
) -> GitHubConnection:
    result = await session.execute(
        select(GitHubConnection).where(GitHubConnection.user_id == user.id)
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        raise HTTPException(
            status_code=404,
            detail="GitHub account is not connected",
        )
    return connection


async def _get_access_token(
    session: AsyncSession,
    connection: GitHubConnection,
    service: GitHubService,
) -> str:
    try:
        token = decrypt_github_token(connection.access_token_encrypted)
        expires_at = connection.expires_at
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= datetime.now(timezone.utc):
                if connection.refresh_token_encrypted is None:
                    raise GitHubInvalidTokenError("GitHub token expired")
                refresh_token = decrypt_github_token(
                    connection.refresh_token_encrypted
                )
                try:
                    refreshed = await service.refresh_token(refresh_token)
                except GitHubOAuthError as exc:
                    raise GitHubInvalidTokenError(
                        "GitHub token refresh failed; reconnect your account"
                    ) from exc
                _update_encrypted_tokens(connection, refreshed)
                await session.commit()
                token = refreshed.access_token
        return token
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    raise RuntimeError("Unreachable GitHub credential state")


def _update_encrypted_tokens(
    connection: GitHubConnection,
    token: OAuthToken,
) -> None:
    connection.access_token_encrypted = encrypt_github_token(token.access_token)
    if token.refresh_token is not None:
        connection.refresh_token_encrypted = encrypt_github_token(token.refresh_token)
    if token.expires_at is not None:
        connection.expires_at = token.expires_at


def _repository_metadata(data: dict[str, Any]) -> dict[str, Any]:
    updated_at = data.get("updated_at")
    parsed_updated_at = (
        datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if isinstance(updated_at, str)
        else None
    )
    return {
        "github_repository_id": data["id"],
        "full_name": data["full_name"],
        "name": data["name"],
        "html_url": data["html_url"],
        "is_private": data["private"],
        "description": data.get("description"),
        "default_branch": data["default_branch"],
        "language": data.get("language"),
        "github_updated_at": parsed_updated_at,
    }


async def _upsert_repository(
    session: AsyncSession,
    user: User,
    connection: GitHubConnection,
    data: dict[str, Any],
) -> Repository:
    metadata = _repository_metadata(data)
    result = await session.execute(
        select(Repository).where(
            Repository.user_id == user.id,
            Repository.github_repository_id == metadata["github_repository_id"],
        )
    )
    repository = result.scalar_one_or_none()
    if repository is None:
        repository = Repository(
            user_id=user.id,
            connection_id=connection.id,
            **metadata,
        )
        session.add(repository)
    else:
        for field, value in metadata.items():
            setattr(repository, field, value)
        repository.connection_id = connection.id
    return repository


async def _owned_repository(
    session: AsyncSession,
    user: User,
    repository_id: UUID,
) -> Repository:
    result = await session.execute(
        select(Repository).where(
            Repository.id == repository_id,
            Repository.user_id == user.id,
        )
    )
    repository = result.scalar_one_or_none()
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return repository


@github_router.post("/connect", response_model=GitHubConnectResponse)
async def connect_github(
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> GitHubConnectResponse:
    try:
        # Fail before the user leaves for GitHub if token-at-rest encryption is absent.
        encrypt_github_token("configuration-check")
        state = create_github_oauth_state(current_user.id)
        state_user_id, state_jti, state_expires_at = github_oauth_state_claims(state)
        if state_user_id != current_user.id:
            raise GitHubConfigurationError("GitHub OAuth state user mismatch")
        authorization_url = service.authorization_url(state)
        session.add(
            GitHubOAuthTransaction(
                user_id=current_user.id,
                purpose=GITHUB_OAUTH_STATE_PURPOSE,
                state_jti_hash=hash_oauth_value(state_jti),
                state_expires_at=state_expires_at,
            )
        )
        await session.commit()
        diagnostics = github_oauth_state_diagnostics(state)
        logger.info(
            "GitHub OAuth state issued: length=%d segments=%s fingerprint=%s",
            diagnostics["state_length"],
            diagnostics["segment_lengths"],
            diagnostics["state_fingerprint"],
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    return GitHubConnectResponse(authorization_url=authorization_url, state=state)


@github_router.get("/callback")
async def github_oauth_callback(
    state: Annotated[str, Query(min_length=1, max_length=4096)],
    session: SessionDependency,
    service: GitHubServiceDependency,
    code: Annotated[str | None, Query(min_length=1, max_length=2048)] = None,
    error: Annotated[str | None, Query(max_length=128)] = None,
) -> RedirectResponse:
    diagnostics = github_oauth_state_diagnostics(state)
    logger.info(
        "GitHub OAuth callback state received: length=%d segments=%s fingerprint=%s",
        diagnostics["state_length"],
        diagnostics["segment_lengths"],
        diagnostics["state_fingerprint"],
    )
    try:
        user_id, state_jti, _ = github_oauth_state_claims(state)
    except GitHubConfigurationError as exc:
        _raise_github_http_error(exc)
    except (jwt.InvalidTokenError, ValueError) as exc:
        logger.warning(
            "GitHub OAuth state validation failed: error=%s length=%d "
            "segments=%s fingerprint=%s",
            type(exc).__name__,
            diagnostics["state_length"],
            diagnostics["segment_lengths"],
            diagnostics["state_fingerprint"],
        )
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired GitHub OAuth state",
        ) from None

    now = datetime.now(timezone.utc)
    consume_result = await session.execute(
        update(GitHubOAuthTransaction)
        .where(
            GitHubOAuthTransaction.state_jti_hash == hash_oauth_value(state_jti),
            GitHubOAuthTransaction.user_id == user_id,
            GitHubOAuthTransaction.purpose == GITHUB_OAUTH_STATE_PURPOSE,
            GitHubOAuthTransaction.state_expires_at > now,
            GitHubOAuthTransaction.state_consumed_at.is_(None),
        )
        .values(state_consumed_at=now)
        .returning(GitHubOAuthTransaction.user_id)
    )
    consumed_user_id = consume_result.scalar_one_or_none()
    if consumed_user_id is None:
        await session.rollback()
        raise HTTPException(
            status_code=400,
            detail="Invalid, expired, or already-used GitHub OAuth state",
        )

    user_result = await session.execute(select(User).where(User.id == consumed_user_id))
    user = user_result.scalar_one_or_none()
    await session.commit()
    if user is None:
        raise HTTPException(status_code=400, detail="OAuth account is unavailable")

    frontend_callback_url = get_settings().github_frontend_callback_url
    if error is not None or code is None:
        return _github_oauth_redirect(
            frontend_callback_url,
            fragment="result=denied" if error is not None else "result=error",
        )

    try:
        token = await service.exchange_code(code)
        github_user = await service.get_authenticated_user(token.access_token)
        encrypted_access_token = encrypt_github_token(token.access_token)
        encrypted_refresh_token = (
            encrypt_github_token(token.refresh_token) if token.refresh_token else None
        )
    except GitHubServiceError as exc:
        logger.warning(
            "GitHub OAuth completion failed: error=%s",
            type(exc).__name__,
        )
        return _github_oauth_redirect(frontend_callback_url, fragment="result=error")

    result = await session.execute(
        select(GitHubConnection).where(GitHubConnection.user_id == user.id)
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        connection = GitHubConnection(
            user_id=user.id,
            github_user_id=github_user["id"],
            github_login=github_user["login"],
            access_token_encrypted=encrypted_access_token,
            refresh_token_encrypted=encrypted_refresh_token,
            scopes=token.scopes,
            expires_at=token.expires_at,
        )
        session.add(connection)
    else:
        if connection.github_user_id != github_user["id"]:
            await session.execute(
                delete(Repository).where(Repository.user_id == user.id)
            )
        connection.github_user_id = github_user["id"]
        connection.github_login = github_user["login"]
        connection.access_token_encrypted = encrypted_access_token
        connection.refresh_token_encrypted = encrypted_refresh_token
        connection.scopes = token.scopes
        connection.expires_at = token.expires_at
    await session.commit()

    handoff_code = secrets.token_urlsafe(32)
    handoff_now = datetime.now(timezone.utc)
    handoff_result = await session.execute(
        update(GitHubOAuthTransaction)
        .where(
            GitHubOAuthTransaction.state_jti_hash == hash_oauth_value(state_jti),
            GitHubOAuthTransaction.user_id == user.id,
            GitHubOAuthTransaction.purpose == GITHUB_OAUTH_STATE_PURPOSE,
            GitHubOAuthTransaction.state_consumed_at.is_not(None),
            GitHubOAuthTransaction.handoff_code_hash.is_(None),
        )
        .values(
            handoff_code_hash=hash_oauth_value(handoff_code),
            handoff_expires_at=handoff_now + GITHUB_OAUTH_HANDOFF_TTL,
            github_login=connection.github_login,
        )
        .returning(GitHubOAuthTransaction.id)
    )
    if handoff_result.scalar_one_or_none() is None:
        await session.rollback()
        return _github_oauth_redirect(frontend_callback_url, fragment="result=error")
    await session.commit()
    return _github_oauth_redirect(
        frontend_callback_url,
        fragment=f"handoff={handoff_code}",
    )


def _github_oauth_redirect(url: str, *, fragment: str) -> RedirectResponse:
    response = RedirectResponse(url=f"{url}#{fragment}", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@github_router.post(
    "/oauth/exchange",
    response_model=GitHubOAuthExchangeResponse,
)
async def exchange_github_oauth_handoff(
    payload: GitHubOAuthExchangeRequest,
    session: SessionDependency,
    current_user: CurrentUserDependency,
) -> GitHubOAuthExchangeResponse:
    now = datetime.now(timezone.utc)
    result = await session.execute(
        update(GitHubOAuthTransaction)
        .where(
            GitHubOAuthTransaction.handoff_code_hash
            == hash_oauth_value(payload.handoff_code),
            GitHubOAuthTransaction.user_id == current_user.id,
            GitHubOAuthTransaction.purpose == GITHUB_OAUTH_STATE_PURPOSE,
            GitHubOAuthTransaction.state_consumed_at.is_not(None),
            GitHubOAuthTransaction.handoff_expires_at > now,
            GitHubOAuthTransaction.handoff_redeemed_at.is_(None),
            GitHubOAuthTransaction.github_login.is_not(None),
        )
        .values(handoff_redeemed_at=now)
        .returning(GitHubOAuthTransaction.github_login)
    )
    github_login = result.scalar_one_or_none()
    if github_login is None:
        await session.rollback()
        raise HTTPException(
            status_code=400,
            detail="Invalid, expired, or already-used GitHub handoff code",
        )
    await session.commit()
    return GitHubOAuthExchangeResponse(connected=True, github_login=github_login)


@github_router.get(
    "/connection",
    response_model=GitHubConnectionStatusResponse,
)
async def get_github_connection_status(
    session: SessionDependency,
    current_user: CurrentUserDependency,
) -> GitHubConnectionStatusResponse:
    result = await session.execute(
        select(GitHubConnection.github_login).where(
            GitHubConnection.user_id == current_user.id
        )
    )
    github_login = result.scalar_one_or_none()
    return GitHubConnectionStatusResponse(
        connected=github_login is not None,
        github_login=github_login,
    )


@github_router.get("/repositories", response_model=list[RepositoryResponse])
async def list_github_repositories(
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> list[RepositoryResponse]:
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, service)
    try:
        repositories = await service.list_repositories(token)
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)

    records = [
        await _upsert_repository(session, current_user, connection, repository)
        for repository in repositories
    ]
    repository_ids = [item["id"] for item in repositories]
    stale_repositories = delete(Repository).where(Repository.user_id == current_user.id)
    if repository_ids:
        stale_repositories = stale_repositories.where(
            Repository.github_repository_id.not_in(repository_ids)
        )
    await session.execute(stale_repositories)
    await session.commit()
    for record in records:
        await session.refresh(record)
    return [RepositoryResponse.model_validate(record) for record in records]


@github_router.delete(
    "/disconnect",
    response_model=GitHubDisconnectResponse,
)
async def disconnect_github(
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> GitHubDisconnectResponse:
    connection = await _get_connection(session, current_user)
    try:
        access_token = decrypt_github_token(connection.access_token_encrypted)
    except GitHubServiceError:
        access_token = ""
    await session.delete(connection)
    await session.commit()
    token_revoked = False
    if access_token:
        try:
            await service.revoke_token(access_token)
            token_revoked = True
        except GitHubServiceError:
            token_revoked = False
    return GitHubDisconnectResponse(
        disconnected=True,
        token_revoked=token_revoked,
    )


@repositories_router.get("/{repository_id}", response_model=RepositoryResponse)
async def get_repository(
    repository_id: UUID,
    session: SessionDependency,
    current_user: CurrentUserDependency,
) -> RepositoryResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    return RepositoryResponse.model_validate(repository)


@repositories_router.post(
    "/{repository_id}/analyze",
    response_model=RepositoryAnalysisResponse,
)
async def analyze_repository(
    repository_id: UUID,
    payload: RepositoryAnalysisRequest,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    github_service: GitHubServiceDependency,
    ai_service: AIServiceDependency,
) -> RepositoryAnalysisResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, github_service)
    owner, name = repository.full_name.split("/", 1)

    try:
        tree = await github_service.get_tree(
            token,
            owner,
            name,
            repository.default_branch,
            include_manifests=True,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)

    readme_entry = next(
        (
            entry
            for entry in tree
            if entry["path"].rsplit("/", 1)[-1].lower().startswith("readme.")
        ),
        None,
    )
    files: list[dict[str, str]] = []
    analyzed_bytes = 0
    readme_path: str | None = None
    omitted_paths = {entry["path"] for entry in tree}

    if (
        readme_entry is not None
        and payload.max_files > 0
        and readme_entry["size"] <= MAX_ANALYSIS_FILE_BYTES
    ):
        try:
            readme_path, readme_content = await github_service.read_readme(
                token,
                owner,
                name,
            )
        except GitHubResourceNotFoundError:
            pass
        except GitHubServiceError as exc:
            _raise_github_http_error(exc)
        else:
            readme_bytes = len(readme_content.encode("utf-8"))
            if (
                readme_bytes <= MAX_ANALYSIS_FILE_BYTES
                and readme_bytes <= MAX_ANALYSIS_CONTEXT_BYTES
            ):
                files.append({"path": readme_path, "content": readme_content})
                analyzed_bytes += readme_bytes
                omitted_paths.discard(readme_path)

    candidates = [
        entry
        for entry in tree
        if not entry["path"].rsplit("/", 1)[-1].lower().startswith("readme.")
    ]

    def file_priority(entry: dict[str, Any]) -> tuple[int, str]:
        path = entry["path"]
        filename = path.rsplit("/", 1)[-1].lower()
        if GitHubService.is_dependency_manifest(filename):
            priority = 2
        else:
            extension = (
                f".{filename.rsplit('.', 1)[-1]}"
                if "." in filename
                else ""
            )
            source_directory = path.lower().startswith(
                ("src/", "app/", "lib/", "server/", "backend/", "frontend/")
            )
            priority = 0 if extension in SUPPORTED_EXTENSIONS and source_directory else 1
        return priority, path

    candidates.sort(key=file_priority)
    for entry in candidates:
        if len(files) >= payload.max_files:
            break
        file_size = entry["size"]
        if (
            file_size > MAX_ANALYSIS_FILE_BYTES
            or file_size > MAX_ANALYSIS_CONTEXT_BYTES - analyzed_bytes
        ):
            continue
        try:
            content = await github_service.read_file(
                token,
                owner,
                name,
                entry["path"],
                include_manifests=True,
            )
        except GitHubServiceError as exc:
            _raise_github_http_error(exc)
        content_bytes = len(content.encode("utf-8"))
        if (
            content_bytes > MAX_ANALYSIS_FILE_BYTES
            or content_bytes > MAX_ANALYSIS_CONTEXT_BYTES - analyzed_bytes
        ):
            continue
        files.append({"path": entry["path"], "content": content})
        analyzed_bytes += content_bytes
        omitted_paths.discard(entry["path"])

    if not tree:
        raise HTTPException(
            status_code=422,
            detail="No supported repository files are available to analyze",
        )

    structure: list[str] = []
    structure_bytes = 0
    for entry in tree:
        path = entry["path"]
        path_bytes = len(path.encode("utf-8"))
        if len(structure) >= MAX_ANALYSIS_STRUCTURE_PATHS:
            break
        if path_bytes > MAX_ANALYSIS_STRUCTURE_BYTES - structure_bytes:
            continue
        structure.append(path)
        structure_bytes += path_bytes
    try:
        return await RepositoryAnalyzer(ai_service).analyze(
            repository_id=str(repository.id),
            repository_name=repository.full_name,
            description=repository.description,
            default_branch=repository.default_branch,
            structure=structure,
            files=files,
            omitted_files=sorted(omitted_paths),
        )
    except AIServiceError as exc:
        _raise_ai_http_error(exc)
    raise RuntimeError("Unreachable repository analysis state")


async def _generate_code_fix_suggestion(
    *,
    repository: Repository,
    payload: CodeFixRequest,
    original_code: str,
    token: str,
    github_service: GitHubService,
    ai_service: AIServiceDependency,
) -> tuple[CodeFixSuggestion, list[str]]:
    owner, name = repository.full_name.split("/", 1)
    try:
        repository_files = await github_service.get_tree(
            token,
            owner,
            name,
            repository.default_branch,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    file_sizes = {
        item["path"]: item["size"]
        for item in repository_files
        if isinstance(item.get("path"), str)
        and isinstance(item.get("size"), int)
        and item["size"] >= 0
    }
    dependency_paths, unresolved_imports, capped_dependency_paths = (
        resolve_related_source_context(
            payload.file_path,
            original_code,
            list(file_sizes),
        )
    )
    related_files: dict[str, str] = {}
    omitted_related_files = list(capped_dependency_paths)
    context_warnings = [
        f"No matching supported repository file was found for import "
        f"'{import_name}'; its API could not be verified."
        for import_name in unresolved_imports[:20]
    ]
    if len(unresolved_imports) > 20:
        context_warnings.append(
            f"{len(unresolved_imports) - 20} additional imports were not resolved."
        )
    if capped_dependency_paths:
        context_warnings.append(
            f"{len(capped_dependency_paths)} additional imported files were "
            "excluded by the dependency file-count limit."
        )
    for path in dependency_paths:
        if file_sizes[path] > MAX_CODE_FIX_CONTEXT_FILE_BYTES:
            omitted_related_files.append(path)
            context_warnings.append(
                f"Imported file '{path}' exceeds the dependency context size limit."
            )
            continue
        try:
            content = await github_service.read_file(
                token,
                owner,
                name,
                path,
                max_bytes=MAX_CODE_FIX_CONTEXT_FILE_BYTES,
                ref=repository.default_branch,
            )
        except (
            GitHubFileError,
            GitHubResourceNotFoundError,
            GitHubResponseError,
        ):
            omitted_related_files.append(path)
            context_warnings.append(
                f"Imported file '{path}' could not be fetched or decoded; "
                "its API could not be verified."
            )
        except GitHubServiceError as exc:
            _raise_github_http_error(exc)
        else:
            if not isinstance(content, str):
                omitted_related_files.append(path)
                context_warnings.append(
                    f"Imported file '{path}' returned invalid text; "
                    "its API could not be verified."
                )
            else:
                related_files[path] = content

    omitted_related_files = list(dict.fromkeys(omitted_related_files))
    if len(omitted_related_files) > 100:
        context_warnings.append(
            f"{len(omitted_related_files) - 100} additional omitted file paths "
            "were not returned."
        )
        omitted_related_files = omitted_related_files[:100]
    try:
        suggestion = await CodeFixer(ai_service).suggest(
            file_path=payload.file_path,
            original_code=original_code,
            finding=payload.to_finding(),
            related_files=related_files,
            omitted_related_files=omitted_related_files,
            context_warnings=context_warnings,
        )
    except CodeFixRequestTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except AIServiceError as exc:
        _raise_ai_http_error(exc)
    return suggestion, list(related_files)


@repositories_router.post(
    "/{repository_id}/fix-code",
    response_model=CodeFixResponse,
)
async def suggest_repository_code_fix(
    repository_id: UUID,
    payload: CodeFixRequest,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    github_service: GitHubServiceDependency,
    ai_service: AIServiceDependency,
) -> CodeFixResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, github_service)
    owner, name = repository.full_name.split("/", 1)

    if not GitHubService.is_supported_path(payload.file_path):
        raise HTTPException(
            status_code=415,
            detail="Code fixes are available only for supported source files",
        )

    try:
        original_code = await github_service.read_file(
            token,
            owner,
            name,
            payload.file_path,
            max_bytes=MAX_CODE_FIX_FILE_BYTES,
            ref=repository.default_branch,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)

    suggestion, related_files = await _generate_code_fix_suggestion(
        repository=repository,
        payload=payload,
        original_code=original_code,
        token=token,
        github_service=github_service,
        ai_service=ai_service,
    )

    return CodeFixResponse(
        repository_id=repository.id,
        file_path=payload.file_path,
        related_finding_title=payload.finding_title,
        original_code=original_code,
        suggested_code=suggestion.result.suggested_code,
        explanation=suggestion.result.explanation,
        related_files=list(related_files),
        omitted_related_files=suggestion.omitted_related_files,
        context_warnings=suggestion.context_warnings,
    )


@repositories_router.post(
    "/{repository_id}/fix-code/preview",
    response_model=CodeDiffPreviewResponse,
    status_code=status.HTTP_201_CREATED,
)
async def preview_repository_code_fix(
    repository_id: UUID,
    payload: CodeFixRequest,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    github_service: GitHubServiceDependency,
    ai_service: AIServiceDependency,
) -> CodeDiffPreviewResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, github_service)
    owner, name = repository.full_name.split("/", 1)
    if not GitHubService.is_supported_path(payload.file_path):
        raise HTTPException(
            status_code=415,
            detail="Code fixes are available only for supported source files",
        )

    try:
        source_file = await github_service.get_file(
            token,
            owner,
            name,
            payload.file_path,
            max_bytes=MAX_CODE_FIX_FILE_BYTES,
            ref=repository.default_branch,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)

    suggestion, related_files = await _generate_code_fix_suggestion(
        repository=repository,
        payload=payload,
        original_code=source_file.content,
        token=token,
        github_service=github_service,
        ai_service=ai_service,
    )
    code_diff = generate_code_diff(
        payload.file_path,
        source_file.content,
        suggestion.result.suggested_code,
    )
    now = datetime.now(timezone.utc)
    preview = CodeFixPreview(
        user_id=current_user.id,
        repository_id=repository.id,
        branch=repository.default_branch,
        file_path=payload.file_path,
        related_finding_title=payload.finding_title,
        original_sha=source_file.sha,
        original_code=source_file.content,
        suggested_code=suggestion.result.suggested_code,
        explanation=suggestion.result.explanation,
        diff=code_diff.unified_diff,
        expires_at=now + CODE_FIX_PREVIEW_TTL,
    )
    session.add(preview)
    await session.commit()
    await session.refresh(preview)
    return CodeDiffPreviewResponse(
        preview_id=preview.id,
        repository_id=repository.id,
        branch=preview.branch,
        file_path=preview.file_path,
        related_finding_title=preview.related_finding_title,
        original_code=preview.original_code,
        suggested_code=preview.suggested_code,
        explanation=preview.explanation,
        diff=code_diff.unified_diff,
        added_lines=code_diff.added_lines,
        removed_lines=code_diff.removed_lines,
        related_files=related_files,
        omitted_related_files=suggestion.omitted_related_files,
        context_warnings=suggestion.context_warnings,
        status="pending",
        created_at=preview.created_at,
        expires_at=preview.expires_at,
    )


@repositories_router.post(
    "/{repository_id}/fix-code/previews/{preview_id}/approve",
    response_model=CodeFixApprovalResponse,
)
async def approve_repository_code_fix(
    repository_id: UUID,
    preview_id: UUID,
    payload: CodeFixApprovalRequest,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    github_service: GitHubServiceDependency,
) -> CodeFixApprovalResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    await session.commit()
    connection = await _get_connection(session, current_user)
    await session.commit()
    token = await _get_access_token(session, connection, github_service)

    result = await session.execute(
        select(CodeFixPreview)
        .where(
            CodeFixPreview.id == preview_id,
            CodeFixPreview.repository_id == repository.id,
            CodeFixPreview.user_id == current_user.id,
        )
        .with_for_update()
    )
    preview = result.scalar_one_or_none()
    if preview is None:
        raise HTTPException(status_code=404, detail="Code fix preview not found")
    if preview.status != "pending":
        raise HTTPException(
            status_code=409,
            detail="Code fix preview is no longer pending approval",
        )
    now = datetime.now(timezone.utc)
    expires_at = preview.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        preview.status = "stale"
        await session.commit()
        raise HTTPException(status_code=410, detail="Code fix preview has expired")

    attempt_result = await session.execute(
        select(CodeFixApprovalAttempt)
        .where(CodeFixApprovalAttempt.preview_id == preview.id)
        .with_for_update()
    )
    attempt = attempt_result.scalar_one_or_none()
    if preview.status != "pending":
        raise HTTPException(
            status_code=409,
            detail="Code fix preview is no longer pending approval",
        )
    if attempt is not None and attempt.state not in {"prepared", "retryable"}:
        if (
            attempt.state == "in_flight"
            and attempt.lease_expires_at is not None
            and attempt.lease_expires_at <= now
        ):
            attempt.state = "manual_review"
            attempt.lease_expires_at = None
            attempt.completed_at = now
            attempt.last_error_code = "dispatch_lease_expired"
            await session.commit()
        raise HTTPException(
            status_code=409,
            detail="Code fix approval is already claimed or requires review",
        )

    approval_marker = str(uuid4()) if attempt is None else attempt.approval_marker
    commit_message = (
        f"{payload.commit_message}\n\nDevMind-Approval: {approval_marker}"
    )
    if len(commit_message) > 200:
        raise HTTPException(
            status_code=422,
            detail="Commit message is too long after adding the approval marker",
        )
    if attempt is not None and attempt.commit_message != commit_message:
        raise HTTPException(
            status_code=409,
            detail="Approval intent differs from the reserved request",
        )
    if attempt is None:
        suggested_bytes = preview.suggested_code.encode("utf-8")
        git_blob = (
            b"blob "
            + str(len(suggested_bytes)).encode("ascii")
            + b"\0"
            + suggested_bytes
        )
        attempt = CodeFixApprovalAttempt(
            preview_id=preview.id,
            user_id=current_user.id,
            repository_id=repository.id,
            github_repository_id=repository.github_repository_id,
            repository_full_name=repository.full_name,
            branch=preview.branch,
            file_path=preview.file_path,
            original_blob_sha=preview.original_sha.lower(),
            suggested_content_sha256=hashlib.sha256(suggested_bytes).hexdigest(),
            expected_blob_sha=hashlib.sha1(git_blob).hexdigest(),
            commit_message=commit_message,
            approval_marker=approval_marker,
        )
        session.add(attempt)
        await session.flush()
    await session.commit()

    owner, name = attempt.repository_full_name.split("/", 1)
    try:
        branch_head_sha = await github_service.get_branch_head_sha(
            token,
            owner,
            name,
            attempt.branch,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    if attempt.original_parent_sha is None:
        if attempt.state != "prepared":
            await _finalize_code_fix_attempt(
                session,
                attempt.id,
                state="manual_review",
                expected_state=attempt.state,
                error_code="original_parent_sha_missing",
            )
            raise HTTPException(
                status_code=409,
                detail="Approval requires manual review before dispatch",
            )
        parent_result = await session.execute(
            select(CodeFixApprovalAttempt)
            .where(
                CodeFixApprovalAttempt.id == attempt.id,
                CodeFixApprovalAttempt.state == "prepared",
            )
            .with_for_update()
        )
        attempt = parent_result.scalar_one_or_none()
        if attempt is None:
            await session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Code fix approval was claimed by another request",
            )
        await session.refresh(attempt, attribute_names=["original_parent_sha"])
        if attempt.original_parent_sha is None:
            attempt.original_parent_sha = branch_head_sha
            await session.commit()
        elif attempt.original_parent_sha != branch_head_sha:
            await session.rollback()
            await _finalize_code_fix_attempt(
                session,
                attempt.id,
                state="conflict",
                expected_state=attempt.state,
                error_code="branch_head_changed",
                stale_preview=True,
            )
            raise HTTPException(
                status_code=409,
                detail="GitHub branch changed after this approval was prepared",
            )
    elif attempt.original_parent_sha != branch_head_sha:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="conflict",
            expected_state=attempt.state,
            error_code="branch_head_changed",
            stale_preview=True,
        )
        raise HTTPException(
            status_code=409,
            detail="GitHub branch changed after this approval was prepared",
        )

    dispatch_result = await session.execute(
        select(CodeFixApprovalAttempt)
        .where(
            CodeFixApprovalAttempt.id == attempt.id,
            CodeFixApprovalAttempt.user_id == current_user.id,
            CodeFixApprovalAttempt.repository_id == repository.id,
        )
        .with_for_update()
    )
    attempt = dispatch_result.scalar_one_or_none()
    if attempt is None or attempt.state not in {"prepared", "retryable"}:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Code fix approval was claimed by another request",
        )
    preview_result = await session.execute(
        select(CodeFixPreview).where(
            CodeFixPreview.id == attempt.preview_id,
            CodeFixPreview.user_id == current_user.id,
            CodeFixPreview.repository_id == repository.id,
        )
    )
    preview = preview_result.scalar_one_or_none()
    if preview is None:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Code fix preview not found")
    now = datetime.now(timezone.utc)
    expires_at = preview.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        attempt.state = "expired" if attempt.attempt_count == 0 else "manual_review"
        attempt.lease_expires_at = None
        attempt.completed_at = now
        attempt.last_error_code = "preview_expired"
        preview.status = "stale"
        await session.commit()
        raise HTTPException(status_code=410, detail="Code fix preview has expired")
    dispatch_started_at = now
    attempt.state = "in_flight"
    attempt.attempt_count += 1
    attempt.dispatch_started_at = dispatch_started_at
    attempt.lease_expires_at = dispatch_started_at + CODE_FIX_APPROVAL_LEASE
    dispatch_lease_expires_at = attempt.lease_expires_at
    attempt.completed_at = None
    attempt.last_error_code = None
    await session.commit()

    try:
        current_file = await github_service.get_file(
            token,
            owner,
            name,
            attempt.file_path,
            max_bytes=MAX_CODE_FIX_FILE_BYTES,
            ref=attempt.original_parent_sha,
        )
    except GitHubServiceError as exc:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="retryable",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code=type(exc).__name__,
        )
        _raise_github_http_error(exc)
    if (
        current_file.sha.lower() != attempt.original_blob_sha.lower()
        or current_file.content != preview.original_code
    ):
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="conflict",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code="original_file_changed",
            stale_preview=True,
        )
        raise HTTPException(
            status_code=409,
            detail="GitHub file changed after this preview; generate a new preview",
        )

    try:
        current_branch_head = await github_service.get_branch_head_sha(
            token,
            owner,
            name,
            attempt.branch,
        )
    except GitHubServiceError as exc:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="retryable",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code=type(exc).__name__,
        )
        _raise_github_http_error(exc)
    if current_branch_head != attempt.original_parent_sha:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="conflict",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code="branch_head_changed_before_dispatch",
            stale_preview=True,
        )
        raise HTTPException(
            status_code=409,
            detail="GitHub branch changed before the code fix could be dispatched",
        )

    try:
        commit_sha = await github_service.update_file(
            token,
            owner,
            name,
            attempt.file_path,
            preview.suggested_code,
            sha=current_file.sha,
            message=attempt.commit_message,
            branch=attempt.branch,
        )
    except GitHubConflictError as exc:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="conflict",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code=type(exc).__name__,
            stale_preview=True,
        )
        raise HTTPException(
            status_code=409,
            detail="GitHub rejected the update because the file changed; generate "
            "a new preview",
        ) from exc
    except GitHubServiceError as exc:
        known_rejection = isinstance(
            exc,
            (
                GitHubConfigurationError,
                GitHubInvalidTokenError,
                GitHubPermissionError,
                GitHubRateLimitError,
                GitHubResourceNotFoundError,
                GitHubFileError,
                GitHubOAuthError,
            ),
        )
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="retryable" if known_rejection else "uncertain",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code=type(exc).__name__,
        )
        _raise_github_http_error(exc)

    try:
        history = await github_service.get_approval_commit_history(
            token,
            owner,
            name,
            branch=attempt.branch,
            path=attempt.file_path,
            marker=attempt.approval_marker,
        )
    except GitHubServiceError as exc:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="manual_review",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code=f"post_write_verification_{type(exc).__name__}",
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "GitHub accepted the update, but its result could not be verified; "
                "the approval requires manual review"
            ),
        ) from exc

    verified_commit_sha = _verified_approval_commit(
        attempt,
        repository,
        history,
        expected_commit_sha=commit_sha,
    )
    if verified_commit_sha is None:
        await _finalize_code_fix_attempt(
            session,
            attempt.id,
            state="manual_review",
            expected_state="in_flight",
            expected_dispatch_started_at=dispatch_started_at,
            expected_lease_expires_at=dispatch_lease_expires_at,
            error_code="post_write_commit_verification_failed",
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "GitHub accepted the update, but its result could not be verified; "
                "the approval requires manual review"
            ),
        )

    await _finalize_code_fix_attempt(
        session,
        attempt.id,
        state="succeeded",
        expected_state="in_flight",
        expected_dispatch_started_at=dispatch_started_at,
        expected_lease_expires_at=dispatch_lease_expires_at,
        resulting_commit_sha=verified_commit_sha,
    )
    return CodeFixApprovalResponse(
        preview_id=attempt.preview_id,
        repository_id=repository.id,
        file_path=attempt.file_path,
        status="approved",
        commit_sha=verified_commit_sha,
        branch=attempt.branch,
    )


async def _finalize_code_fix_attempt(
    session: AsyncSession,
    attempt_id: UUID,
    *,
    state: str,
    expected_state: str,
    expected_dispatch_started_at: datetime | None = None,
    expected_lease_expires_at: datetime | None = None,
    error_code: str | None = None,
    resulting_commit_sha: str | None = None,
    stale_preview: bool = False,
) -> None:
    result = await session.execute(
        select(CodeFixApprovalAttempt)
        .where(CodeFixApprovalAttempt.id == attempt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    attempt = result.scalar_one_or_none()
    if attempt is None or attempt.state != expected_state:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Code fix approval lease is no longer owned by this request",
        )
    if expected_state == "in_flight":
        if (
            expected_dispatch_started_at is None
            or expected_lease_expires_at is None
            or attempt.dispatch_started_at is None
            or attempt.lease_expires_at is None
        ):
            await session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Code fix approval lease is no longer owned by this request",
            )
        stored_dispatch_started_at = attempt.dispatch_started_at
        stored_lease_expires_at = attempt.lease_expires_at
        if stored_dispatch_started_at.tzinfo is None:
            stored_dispatch_started_at = stored_dispatch_started_at.replace(
                tzinfo=timezone.utc
            )
        if stored_lease_expires_at.tzinfo is None:
            stored_lease_expires_at = stored_lease_expires_at.replace(
                tzinfo=timezone.utc
            )
        now = datetime.now(timezone.utc)
        if (
            stored_dispatch_started_at != expected_dispatch_started_at
            or stored_lease_expires_at != expected_lease_expires_at
            or stored_lease_expires_at <= now
        ):
            await session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Code fix approval lease is no longer owned by this request",
            )
    preview_result = await session.execute(
        select(CodeFixPreview)
        .where(CodeFixPreview.id == attempt.preview_id)
        .with_for_update()
    )
    preview = preview_result.scalar_one()
    now = datetime.now(timezone.utc)
    attempt.state = state
    attempt.lease_expires_at = None
    attempt.last_error_code = error_code
    attempt.completed_at = now if state in {"succeeded", "conflict", "manual_review"} else None
    attempt.resulting_commit_sha = resulting_commit_sha
    if state == "succeeded":
        preview.status = "approved"
        preview.commit_sha = resulting_commit_sha
        preview.approved_at = now
    elif stale_preview:
        preview.status = "stale"
    await session.commit()


@repositories_router.post(
    "/{repository_id}/fix-code/previews/{preview_id}/reconcile",
    response_model=CodeFixReconciliationResponse,
)
async def reconcile_repository_code_fix(
    repository_id: UUID,
    preview_id: UUID,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    github_service: GitHubServiceDependency,
) -> CodeFixReconciliationResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, github_service)
    await session.commit()

    result = await session.execute(
        select(CodeFixApprovalAttempt)
        .where(
            CodeFixApprovalAttempt.preview_id == preview_id,
            CodeFixApprovalAttempt.repository_id == repository.id,
            CodeFixApprovalAttempt.user_id == current_user.id,
        )
        .with_for_update()
    )
    attempt = result.scalar_one_or_none()
    if attempt is None:
        raise HTTPException(status_code=404, detail="Code fix approval not found")
    now = datetime.now(timezone.utc)
    eligible = attempt.state in {"uncertain", "manual_review"}
    if attempt.state in {"in_flight", "reconciling"}:
        eligible = (
            attempt.lease_expires_at is not None
            and attempt.lease_expires_at <= now
        )
    if not eligible:
        raise HTTPException(
            status_code=409,
            detail="Code fix approval is not ready for reconciliation",
        )

    preview_result = await session.execute(
        select(CodeFixPreview).where(
            CodeFixPreview.id == attempt.preview_id,
            CodeFixPreview.user_id == current_user.id,
            CodeFixPreview.repository_id == repository.id,
        )
    )
    preview = preview_result.scalar_one_or_none()
    if preview is None:
        raise HTTPException(status_code=404, detail="Code fix preview not found")

    if attempt.original_parent_sha is None:
        attempt.state = "manual_review"
        attempt.lease_expires_at = None
        attempt.completed_at = now
        attempt.last_error_code = "original_parent_sha_missing"
        await session.commit()
        return CodeFixReconciliationResponse(
            preview_id=preview_id,
            repository_id=repository_id,
            status="manual_review",
        )

    lease_expires_at = now + CODE_FIX_APPROVAL_LEASE
    attempt.state = "reconciling"
    attempt.lease_expires_at = lease_expires_at
    attempt.completed_at = None
    await session.commit()

    repository_owner, repository_name = attempt.repository_full_name.split("/", 1)
    repository_matches = (
        repository.github_repository_id == attempt.github_repository_id
        and repository.full_name == attempt.repository_full_name
    )
    history = None
    history_error: str | None = None
    if repository_matches:
        try:
            history = await github_service.get_approval_commit_history(
                token,
                repository_owner,
                repository_name,
                branch=attempt.branch,
                path=attempt.file_path,
                marker=attempt.approval_marker,
            )
        except GitHubServiceError as exc:
            history_error = type(exc).__name__
    else:
        history_error = "repository_identity_mismatch"

    verified_commit_sha = (
        _verified_approval_commit(attempt, repository, history)
        if history is not None and repository_matches
        else None
    )
    if history is None or not history.complete or len(history.commits) != 1:
        history_error = history_error or "approval_history_incomplete_or_ambiguous"
    elif verified_commit_sha is None:
        history_error = "approval_commit_verification_failed"

    await _finalize_code_fix_reconciliation(
        session,
        attempt_id=attempt.id,
        lease_expires_at=lease_expires_at,
        resulting_commit_sha=verified_commit_sha,
        error_code=history_error,
    )
    return CodeFixReconciliationResponse(
        preview_id=preview_id,
        repository_id=repository_id,
        status="approved" if verified_commit_sha else "manual_review",
        commit_sha=verified_commit_sha,
    )


def _verified_approval_commit(
    attempt: CodeFixApprovalAttempt,
    repository: Repository,
    history: Any,
    *,
    expected_commit_sha: str | None = None,
) -> str | None:
    if (
        not history.complete
        or repository.github_repository_id != attempt.github_repository_id
        or history.repository_full_name != attempt.repository_full_name
        or history.repository_full_name != repository.full_name
        or history.branch != attempt.branch
        or history.path != attempt.file_path
        or len(history.commits) != 1
        or attempt.original_parent_sha is None
    ):
        return None
    candidate = history.commits[0]
    marker_line = f"DevMind-Approval: {attempt.approval_marker}"
    if (
        candidate.path != attempt.file_path
        or marker_line not in candidate.message.splitlines()
        or candidate.parent_shas != (attempt.original_parent_sha,)
        or candidate.blob_sha is None
        or candidate.blob_sha.lower() != attempt.expected_blob_sha.lower()
        or len(candidate.sha) != 40
        or any(character not in "0123456789abcdefABCDEF" for character in candidate.sha)
        or (
            expected_commit_sha is not None
            and candidate.sha.lower() != expected_commit_sha.lower()
        )
    ):
        return None
    return candidate.sha


async def _finalize_code_fix_reconciliation(
    session: AsyncSession,
    *,
    attempt_id: UUID,
    lease_expires_at: datetime,
    resulting_commit_sha: str | None,
    error_code: str | None,
) -> None:
    result = await session.execute(
        select(CodeFixApprovalAttempt)
        .where(CodeFixApprovalAttempt.id == attempt_id)
        .with_for_update()
    )
    attempt = result.scalar_one_or_none()
    if (
        attempt is None
        or attempt.state != "reconciling"
        or attempt.lease_expires_at != lease_expires_at
    ):
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Reconciliation lease expired; retry the read-only check",
        )

    preview_result = await session.execute(
        select(CodeFixPreview)
        .where(CodeFixPreview.id == attempt.preview_id)
        .with_for_update()
    )
    preview = preview_result.scalar_one_or_none()
    if preview is None:
        await session.rollback()
        raise HTTPException(status_code=404, detail="Code fix preview not found")
    now = datetime.now(timezone.utc)
    attempt.lease_expires_at = None
    attempt.completed_at = now
    attempt.last_error_code = error_code
    if resulting_commit_sha is not None:
        attempt.state = "succeeded"
        attempt.resulting_commit_sha = resulting_commit_sha
        preview.status = "approved"
        preview.commit_sha = resulting_commit_sha
        preview.approved_at = now
    else:
        attempt.state = "manual_review"
    await session.commit()


@repositories_router.get(
    "/{repository_id}/tree",
    response_model=RepositoryTreeResponse,
)
async def get_repository_tree(
    repository_id: UUID,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> RepositoryTreeResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, service)
    owner, name = repository.full_name.split("/", 1)
    try:
        files = await service.get_tree(
            token,
            owner,
            name,
            repository.default_branch,
        )
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    return RepositoryTreeResponse(repository_id=repository.id, files=files)


@repositories_router.get(
    "/{repository_id}/files/content",
    response_model=RepositoryFileResponse,
)
async def get_repository_file(
    repository_id: UUID,
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> RepositoryFileResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, service)
    owner, name = repository.full_name.split("/", 1)
    try:
        content = await service.read_file(token, owner, name, path)
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    return RepositoryFileResponse(
        repository_id=repository.id,
        path=path,
        content=content,
    )


@repositories_router.get(
    "/{repository_id}/readme",
    response_model=RepositoryFileResponse,
)
async def get_repository_readme(
    repository_id: UUID,
    session: SessionDependency,
    current_user: CurrentUserDependency,
    service: GitHubServiceDependency,
) -> RepositoryFileResponse:
    repository = await _owned_repository(session, current_user, repository_id)
    connection = await _get_connection(session, current_user)
    token = await _get_access_token(session, connection, service)
    owner, name = repository.full_name.split("/", 1)
    try:
        readme, content = await service.read_readme(token, owner, name)
    except GitHubServiceError as exc:
        _raise_github_http_error(exc)
    return RepositoryFileResponse(
        repository_id=repository.id,
        path=readme,
        content=content,
    )
