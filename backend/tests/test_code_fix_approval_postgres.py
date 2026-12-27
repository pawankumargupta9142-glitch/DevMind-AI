import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import uuid

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from postgres_test_guard import require_disposable_postgres_test_url

_test_database_url = require_disposable_postgres_test_url()

from fastapi import HTTPException

from app.api.v1 import github as github_api
from app.models.code_fix_approval_attempt import CodeFixApprovalAttempt
from app.models.code_fix_preview import CodeFixPreview
from app.models.github_connection import GitHubConnection
from app.models.repository import Repository
from app.models.user import User
from app.schemas.code_fix import CodeFixApprovalRequest
from app.services.github_service import (
    GitHubApprovalCommit,
    GitHubApprovalHistory,
    GitHubFileContent,
)

pytestmark = pytest.mark.postgres_integration


class MockApprovalGitHubService:
    def __init__(self) -> None:
        self.read_started = asyncio.Event()
        self.allow_read_to_finish = asyncio.Event()
        self.history_read_started = asyncio.Event()
        self.allow_history_read_to_finish = asyncio.Event()
        self.history_result = GitHubApprovalHistory(
            repository_full_name="",
            branch="",
            path="",
            commits=(),
            complete=True,
        )
        self.auto_approval_history = True
        self.history_calls = 0
        self.writes: list[dict[str, str]] = []
        self.sessions_by_task: dict[asyncio.Task[object] | None, AsyncSession] = {}
        self.branch_head_sha = "c" * 40

    async def _wait_for_gate(
        self,
        event: asyncio.Event,
        *,
        event_name: str,
    ) -> None:
        task = asyncio.current_task()
        task_name = task.get_name() if task is not None else "<no-task>"
        try:
            await asyncio.wait_for(event.wait(), timeout=10)
        except TimeoutError as exc:
            raise AssertionError(
                f"Task {task_name} timed out waiting for mock event {event_name}"
            ) from exc

    async def get_branch_head_sha(
        self,
        _token: str,
        _owner: str,
        _name: str,
        branch: str,
    ) -> str:
        assert not self.sessions_by_task[asyncio.current_task()].in_transaction()
        assert branch == "main"
        return self.branch_head_sha

    async def get_file(
        self,
        _token: str,
        _owner: str,
        _name: str,
        path: str,
        *,
        max_bytes: int,
        ref: str,
    ) -> GitHubFileContent:
        task = asyncio.current_task()
        session = self.sessions_by_task[task]
        assert not session.in_transaction()
        assert max_bytes > 0
        assert ref == self.branch_head_sha
        self.read_started.set()
        await self._wait_for_gate(
            self.allow_read_to_finish,
            event_name="allow_read_to_finish",
        )
        return GitHubFileContent(path=path, content="before\n", sha="a" * 40)

    async def update_file(
        self,
        _token: str,
        _owner: str,
        _name: str,
        path: str,
        content: str,
        *,
        sha: str,
        message: str,
        branch: str,
    ) -> str:
        task = asyncio.current_task()
        session = self.sessions_by_task[task]
        assert not session.in_transaction()
        self.writes.append(
            {
                "path": path,
                "content": content,
                "sha": sha,
                "message": message,
                "branch": branch,
            }
        )
        if self.auto_approval_history:
            marker_line = next(
                line
                for line in message.splitlines()
                if line.startswith("DevMind-Approval: ")
            )
            marker = marker_line.removeprefix("DevMind-Approval: ")
            content_bytes = content.encode("utf-8")
            git_blob = (
                b"blob "
                + str(len(content_bytes)).encode("ascii")
                + b"\0"
                + content_bytes
            )
            self.history_result = GitHubApprovalHistory(
                repository_full_name=f"{_owner}/{_name}",
                branch=branch,
                path=path,
                commits=(
                    GitHubApprovalCommit(
                        sha="b" * 40,
                        parent_shas=(self.branch_head_sha,),
                        message=message,
                        path=path,
                        blob_sha=hashlib.sha1(git_blob).hexdigest(),
                    ),
                ),
                complete=True,
            )
        return "b" * 40

    async def get_approval_commit_history(
        self,
        _token: str,
        _owner: str,
        _name: str,
        *,
        branch: str,
        path: str,
        marker: str,
    ) -> GitHubApprovalHistory:
        task = asyncio.current_task()
        assert not self.sessions_by_task[task].in_transaction()
        assert branch == "main"
        assert path == "src/main.py"
        assert marker
        self.history_calls += 1
        self.history_read_started.set()
        await self._wait_for_gate(
            self.allow_history_read_to_finish,
            event_name="allow_history_read_to_finish",
        )
        return self.history_result


@pytest.fixture
def postgres_session_factory():
    engine = create_async_engine(_test_database_url, poolclass=NullPool)
    factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        async def verify_connection() -> None:
            try:
                async with engine.connect():
                    pass
            except SQLAlchemyError:
                pytest.fail(
                    "Could not connect to the guarded local PostgreSQL test database; "
                    "connection details are suppressed",
                    pytrace=False,
                )

        asyncio.run(verify_connection())
        yield factory
    finally:
        asyncio.run(engine.dispose())


async def _create_owner_and_preview(
    factory: async_sessionmaker[AsyncSession],
    *,
    email: str,
    expires_at: datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    user_id = uuid.uuid4()
    connection_id = uuid.uuid4()
    repository_id = uuid.uuid4()
    preview_id = uuid.uuid4()
    async with factory() as session:
        user = User(
            id=user_id,
            email=email,
            password_hash="integration-test-hash",
        )
        connection = GitHubConnection(
            id=connection_id,
            user_id=user_id,
            github_user_id=user_id.int % 1_000_000,
            github_login=f"test-{user_id.hex[:8]}",
            access_token_encrypted="test-token-is-never-decrypted",
            scopes="contents:write",
        )
        repository = Repository(
            id=repository_id,
            user_id=user_id,
            connection_id=connection_id,
            github_repository_id=repository_id.int % 1_000_000,
            full_name=f"test-owner-{user_id.hex[:8]}/test-repo",
            name="test-repo",
            html_url="https://github.com/test-owner/test-repo",
            is_private=True,
            default_branch="main",
        )
        preview = CodeFixPreview(
            id=preview_id,
            user_id=user_id,
            repository_id=repository_id,
            branch="main",
            file_path="src/main.py",
            related_finding_title="Integration test finding",
            original_sha="a" * 40,
            original_code="before\n",
            suggested_code="after\n",
            explanation="Integration test change.",
            diff="diff",
            expires_at=expires_at or datetime.now(timezone.utc) + timedelta(minutes=30),
        )
        session.add_all([user, connection])
        await session.flush()
        session.add(repository)
        await session.flush()
        session.add(preview)
        await session.commit()
    return user_id, repository_id, preview_id


async def _cleanup_users(
    factory: async_sessionmaker[AsyncSession],
    user_ids: list[uuid.UUID],
) -> None:
    async with factory() as session:
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.commit()


def _mock_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    async def access_token(*_args: object) -> str:
        return "mock-github-access-token"

    monkeypatch.setattr(github_api, "_get_access_token", access_token)


def test_concurrent_approvals_claim_once_and_finalize_consistently(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_access_token(monkeypatch)
    service = MockApprovalGitHubService()
    user_id, repository_id, preview_id = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
        )
    )

    async def run_concurrent_approvals():
        async def approve_once():
            async with postgres_session_factory() as session:
                service.sessions_by_task[asyncio.current_task()] = session
                user = await session.get(User, user_id)
                assert user is not None
                return await github_api.approve_repository_code_fix(
                    repository_id,
                    preview_id,
                    CodeFixApprovalRequest(commit_message="Apply integration test fix"),
                    session,
                    user,
                    service,
                )

        first = asyncio.create_task(
            approve_once(),
            name="first-concurrent-approval",
        )
        second: asyncio.Task[object] | None = None
        try:
            try:
                await asyncio.wait_for(service.read_started.wait(), timeout=10)
            except TimeoutError as exc:
                raise AssertionError(
                    "first-concurrent-approval did not reach the GitHub file-read "
                    "barrier"
                ) from exc
            service.allow_read_to_finish.set()
            try:
                await asyncio.wait_for(
                    service.history_read_started.wait(),
                    timeout=10,
                )
            except TimeoutError as exc:
                raise AssertionError(
                    "first-concurrent-approval did not reach the GitHub history "
                    "barrier after file-read release"
                ) from exc
            assert not first.done(), (
                "first approval must remain paused in external history lookup"
            )
            second = asyncio.create_task(
                approve_once(),
                name="competing-approval",
            )
            with pytest.raises(HTTPException) as second_error:
                try:
                    await asyncio.wait_for(second, timeout=10)
                except TimeoutError as exc:
                    if second.cancelled():
                        second_task_state = "cancelled by the timeout"
                    elif second.done() and second.exception() is not None:
                        second_task_state = "done with exception"
                    else:
                        second_task_state = "still pending"
                    raise AssertionError(
                        f"competing-approval did not return HTTP 409 within 10 "
                        f"seconds ({second_task_state})"
                    ) from exc
            assert second_error.value.status_code == 409
        finally:
            service.allow_read_to_finish.set()
            service.allow_history_read_to_finish.set()
        try:
            return await asyncio.wait_for(first, timeout=10)
        except TimeoutError as exc:
            raise AssertionError(
                "first-concurrent-approval did not finish after releasing "
                "allow_history_read_to_finish"
            ) from exc

    try:
        response = asyncio.run(run_concurrent_approvals())
        assert response.status == "approved"
        assert len(service.writes) == 1
        assert service.history_calls == 1
        assert "DevMind-Approval: " in service.writes[0]["message"]

        async def inspect_final_state():
            async with postgres_session_factory() as session:
                preview = await session.get(CodeFixPreview, preview_id)
                result = await session.execute(
                    select(CodeFixApprovalAttempt).where(
                        CodeFixApprovalAttempt.preview_id == preview_id
                    )
                )
                attempt = result.scalar_one()
                assert preview is not None
                assert preview.status == "approved"
                assert preview.commit_sha == "b" * 40
                assert attempt.state == "succeeded"
                assert attempt.resulting_commit_sha == "b" * 40
                assert attempt.completed_at is not None
                assert attempt.lease_expires_at is None

        asyncio.run(inspect_final_state())

        async def reject_duplicate():
            async with postgres_session_factory() as session:
                user = await session.get(User, user_id)
                assert user is not None
                with pytest.raises(HTTPException) as error:
                    await github_api.approve_repository_code_fix(
                        repository_id,
                        preview_id,
                        CodeFixApprovalRequest(
                            commit_message="Apply integration test fix"
                        ),
                        session,
                        user,
                        service,
                    )
                assert error.value.status_code == 409

        asyncio.run(reject_duplicate())
        assert len(service.writes) == 1
    finally:
        asyncio.run(_cleanup_users(postgres_session_factory, [user_id]))


def test_owner_check_and_expired_preview_never_dispatch(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_access_token(monkeypatch)
    service = MockApprovalGitHubService()
    owner_id, repository_id, preview_id = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
    )
    other_id, other_repository_id, _ = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
        )
    )

    async def verify_rejections():
        async with postgres_session_factory() as session:
            other_user = await session.get(User, other_id)
            assert other_user is not None
            with pytest.raises(HTTPException) as reconcile_ownership_error:
                await github_api.reconcile_repository_code_fix(
                    repository_id,
                    preview_id,
                    session,
                    other_user,
                    service,
                )
            assert reconcile_ownership_error.value.status_code == 404
        async with postgres_session_factory() as session:
            other_user = await session.get(User, other_id)
            assert other_user is not None
            with pytest.raises(HTTPException) as ownership_error:
                await github_api.approve_repository_code_fix(
                    repository_id,
                    preview_id,
                    CodeFixApprovalRequest(commit_message="Unauthorized"),
                    session,
                    other_user,
                    service,
                )
            assert ownership_error.value.status_code == 404

        async with postgres_session_factory() as session:
            owner = await session.get(User, owner_id)
            assert owner is not None
            with pytest.raises(HTTPException) as expiration_error:
                await github_api.approve_repository_code_fix(
                    repository_id,
                    preview_id,
                    CodeFixApprovalRequest(commit_message="Expired"),
                    session,
                    owner,
                    service,
                )
            assert expiration_error.value.status_code == 410

        async with postgres_session_factory() as session:
            preview = await session.get(CodeFixPreview, preview_id)
            assert preview is not None
            assert preview.status == "stale"
            attempt_count = await session.scalar(
                select(CodeFixApprovalAttempt.id).where(
                    CodeFixApprovalAttempt.preview_id == preview_id
                )
            )
            assert attempt_count is None

    try:
        asyncio.run(verify_rejections())
        assert service.writes == []
        assert not service.read_started.is_set()
    finally:
        asyncio.run(
            _cleanup_users(
                postgres_session_factory,
                [owner_id, other_id],
            )
        )


def test_expired_dispatch_lease_requires_review_without_github_write(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_access_token(monkeypatch)
    service = MockApprovalGitHubService()
    user_id, repository_id, preview_id = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
        )
    )

    async def seed_expired_attempt():
        async with postgres_session_factory() as session:
            preview = await session.get(CodeFixPreview, preview_id)
            repository = await session.get(Repository, repository_id)
            assert preview is not None
            assert repository is not None
            marker = str(uuid.uuid4())
            started = datetime.now(timezone.utc) - timedelta(minutes=5)
            attempt = CodeFixApprovalAttempt(
                preview_id=preview_id,
                user_id=user_id,
                repository_id=repository_id,
                github_repository_id=repository.github_repository_id,
                repository_full_name=repository.full_name,
                branch=preview.branch,
                file_path=preview.file_path,
                original_blob_sha="a" * 40,
                suggested_content_sha256="b" * 64,
                expected_blob_sha="c" * 40,
                original_parent_sha="c" * 40,
                commit_message=f"Apply test\n\nDevMind-Approval: {marker}",
                approval_marker=marker,
                state="in_flight",
                attempt_count=1,
                dispatch_started_at=started,
                lease_expires_at=started + timedelta(minutes=1),
            )
            session.add(attempt)
            await session.commit()

    asyncio.run(seed_expired_attempt())

    async def reject_expired_lease():
        async with postgres_session_factory() as session:
            user = await session.get(User, user_id)
            assert user is not None
            with pytest.raises(HTTPException) as error:
                await github_api.approve_repository_code_fix(
                    repository_id,
                    preview_id,
                    CodeFixApprovalRequest(commit_message="Apply test"),
                    session,
                    user,
                    service,
                )
            assert error.value.status_code == 409
        async with postgres_session_factory() as session:
            attempt_result = await session.execute(
                select(CodeFixApprovalAttempt).where(
                    CodeFixApprovalAttempt.preview_id == preview_id
                )
            )
            attempt = attempt_result.scalar_one()
            assert attempt.state == "manual_review"
            assert attempt.lease_expires_at is None
            assert attempt.last_error_code == "dispatch_lease_expired"

    try:
        asyncio.run(reject_expired_lease())
        assert service.writes == []
        assert not service.read_started.is_set()
    finally:
        asyncio.run(_cleanup_users(postgres_session_factory, [user_id]))


def test_concurrent_reconciliation_is_fenced_and_never_writes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_access_token(monkeypatch)
    service = MockApprovalGitHubService()
    user_id, repository_id, preview_id = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
        )
    )
    marker = str(uuid.uuid4())
    parent_sha = "c" * 40
    expected_blob_sha = hashlib.sha1(
        b"blob 6\0after\n"
    ).hexdigest()

    async def seed_attempt():
        async with postgres_session_factory() as session:
            preview = await session.get(CodeFixPreview, preview_id)
            repository = await session.get(Repository, repository_id)
            assert preview is not None
            assert repository is not None
            started = datetime.now(timezone.utc) - timedelta(minutes=5)
            session.add(
                CodeFixApprovalAttempt(
                    preview_id=preview_id,
                    user_id=user_id,
                    repository_id=repository_id,
                    github_repository_id=repository.github_repository_id,
                    repository_full_name=repository.full_name,
                    branch=preview.branch,
                    file_path=preview.file_path,
                    original_blob_sha="a" * 40,
                    suggested_content_sha256=hashlib.sha256(
                        b"after\n"
                    ).hexdigest(),
                    expected_blob_sha=expected_blob_sha,
                    original_parent_sha=parent_sha,
                    commit_message=f"Apply test\n\nDevMind-Approval: {marker}",
                    approval_marker=marker,
                    state="manual_review",
                    attempt_count=1,
                    dispatch_started_at=started,
                    completed_at=started,
                    last_error_code="network_timeout",
                )
            )
            await session.commit()

    asyncio.run(seed_attempt())
    service.history_result = GitHubApprovalHistory(
        repository_full_name=f"test-owner-{user_id.hex[:8]}/test-repo",
        branch="main",
        path="src/main.py",
        commits=(
            GitHubApprovalCommit(
                sha="d" * 40,
                parent_shas=(parent_sha,),
                message=f"Apply test\n\nDevMind-Approval: {marker}",
                path="src/main.py",
                blob_sha=expected_blob_sha,
            ),
        ),
        complete=True,
    )
    service.auto_approval_history = False

    async def run_concurrent_reconciliation():
        async def reconcile_once():
            async with postgres_session_factory() as session:
                task = asyncio.current_task()
                service.sessions_by_task[task] = session
                user = await session.get(User, user_id)
                assert user is not None
                return await github_api.reconcile_repository_code_fix(
                    repository_id,
                    preview_id,
                    session,
                    user,
                    service,
                )

        first = asyncio.create_task(reconcile_once())
        await asyncio.wait_for(service.history_read_started.wait(), timeout=10)
        second = asyncio.create_task(reconcile_once())
        try:
            with pytest.raises(HTTPException) as second_error:
                await asyncio.wait_for(second, timeout=10)
            assert second_error.value.status_code == 409
        finally:
            service.allow_history_read_to_finish.set()
        return await asyncio.wait_for(first, timeout=10)

    try:
        response = asyncio.run(run_concurrent_reconciliation())
        assert response.status == "approved"
        assert response.commit_sha == "d" * 40
        assert service.history_calls == 1
        assert service.writes == []

        async def inspect_final_state():
            async with postgres_session_factory() as session:
                preview = await session.get(CodeFixPreview, preview_id)
                attempt_result = await session.execute(
                    select(CodeFixApprovalAttempt).where(
                        CodeFixApprovalAttempt.preview_id == preview_id
                    )
                )
                attempt = attempt_result.scalar_one()
                assert preview is not None
                assert preview.status == "approved"
                assert preview.commit_sha == "d" * 40
                assert attempt.state == "succeeded"
                assert attempt.resulting_commit_sha == "d" * 40
                assert attempt.lease_expires_at is None

        asyncio.run(inspect_final_state())
    finally:
        asyncio.run(_cleanup_users(postgres_session_factory, [user_id]))


def test_stale_approval_finalizer_cannot_overwrite_reconciliation_takeover(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_access_token(monkeypatch)
    service = MockApprovalGitHubService()
    user_id, repository_id, preview_id = asyncio.run(
        _create_owner_and_preview(
            postgres_session_factory,
            email=f"{uuid.uuid4()}@integration.test",
        )
    )
    marker = str(uuid.uuid4())
    dispatch_started_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    dispatch_lease_expires_at = dispatch_started_at + timedelta(minutes=2)
    parent_sha = "c" * 40
    expected_blob_sha = hashlib.sha1(b"blob 6\0after\n").hexdigest()

    async def seed_attempt() -> None:
        async with postgres_session_factory() as session:
            repository = await session.get(Repository, repository_id)
            preview = await session.get(CodeFixPreview, preview_id)
            assert repository is not None
            assert preview is not None
            session.add(
                CodeFixApprovalAttempt(
                    preview_id=preview_id,
                    user_id=user_id,
                    repository_id=repository_id,
                    github_repository_id=repository.github_repository_id,
                    repository_full_name=repository.full_name,
                    branch=preview.branch,
                    file_path=preview.file_path,
                    original_blob_sha="a" * 40,
                    suggested_content_sha256=hashlib.sha256(
                        b"after\n"
                    ).hexdigest(),
                    expected_blob_sha=expected_blob_sha,
                    original_parent_sha=parent_sha,
                    commit_message=f"Apply test\n\nDevMind-Approval: {marker}",
                    approval_marker=marker,
                    state="in_flight",
                    attempt_count=1,
                    dispatch_started_at=dispatch_started_at,
                    lease_expires_at=dispatch_lease_expires_at,
                )
            )
            await session.commit()

    asyncio.run(seed_attempt())
    service.history_result = GitHubApprovalHistory(
        repository_full_name=f"test-owner-{user_id.hex[:8]}/test-repo",
        branch="main",
        path="src/main.py",
        commits=(
            GitHubApprovalCommit(
                sha="d" * 40,
                parent_shas=(parent_sha,),
                message=f"Apply test\n\nDevMind-Approval: {marker}",
                path="src/main.py",
                blob_sha=expected_blob_sha,
            ),
        ),
        complete=True,
    )
    service.auto_approval_history = False

    async def run_takeover_and_stale_finalizer() -> None:
        async def reconcile() -> None:
            async with postgres_session_factory() as session:
                task = asyncio.current_task()
                service.sessions_by_task[task] = session
                user = await session.get(User, user_id)
                assert user is not None
                await github_api.reconcile_repository_code_fix(
                    repository_id,
                    preview_id,
                    session,
                    user,
                    service,
                )

        reconciliation = asyncio.create_task(reconcile())
        await asyncio.wait_for(service.history_read_started.wait(), timeout=10)

        async with postgres_session_factory() as stale_session:
            attempt_id = await stale_session.scalar(
                select(CodeFixApprovalAttempt.id).where(
                    CodeFixApprovalAttempt.preview_id == preview_id
                )
            )
            assert attempt_id is not None
            with pytest.raises(HTTPException) as stale_error:
                await github_api._finalize_code_fix_attempt(
                    stale_session,
                    attempt_id=attempt_id,
                    state="uncertain",
                    expected_state="in_flight",
                    expected_dispatch_started_at=dispatch_started_at,
                    expected_lease_expires_at=dispatch_lease_expires_at,
                    error_code="late_timeout",
                )
            assert stale_error.value.status_code == 409

        async with postgres_session_factory() as inspect_session:
            attempt = await inspect_session.scalar(
                select(CodeFixApprovalAttempt).where(
                    CodeFixApprovalAttempt.preview_id == preview_id
                )
            )
            preview = await inspect_session.get(CodeFixPreview, preview_id)
            assert attempt is not None
            assert preview is not None
            assert attempt.state == "reconciling"
            assert preview.status == "pending"

        service.allow_history_read_to_finish.set()
        await asyncio.wait_for(reconciliation, timeout=10)

    try:
        asyncio.run(run_takeover_and_stale_finalizer())
        assert service.history_calls == 1
        assert service.writes == []

        async def inspect_final_state() -> None:
            async with postgres_session_factory() as session:
                attempt = await session.scalar(
                    select(CodeFixApprovalAttempt).where(
                        CodeFixApprovalAttempt.preview_id == preview_id
                    )
                )
                preview = await session.get(CodeFixPreview, preview_id)
                assert attempt is not None
                assert preview is not None
                assert attempt.state == "succeeded"
                assert attempt.resulting_commit_sha == "d" * 40
                assert attempt.lease_expires_at is None
                assert preview.status == "approved"
                assert preview.commit_sha == "d" * 40

        asyncio.run(inspect_final_state())
    finally:
        service.allow_history_read_to_finish.set()
        asyncio.run(_cleanup_users(postgres_session_factory, [user_id]))
