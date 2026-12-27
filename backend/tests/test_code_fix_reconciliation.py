from dataclasses import replace

import pytest

from app.api.v1.github import _verified_approval_commit
from app.models.code_fix_approval_attempt import CodeFixApprovalAttempt
from app.models.repository import Repository
from app.services.github_service import (
    GitHubApprovalCommit,
    GitHubApprovalHistory,
)


@pytest.fixture
def approval_evidence():
    attempt = CodeFixApprovalAttempt(
        repository_full_name="owner/repo",
        github_repository_id=123,
        branch="main",
        file_path="src/main.py",
        original_parent_sha="a" * 40,
        expected_blob_sha="b" * 40,
        approval_marker="12345678-1234-1234-1234-123456789abc",
    )
    repository = Repository(
        full_name="owner/repo",
        github_repository_id=123,
    )
    marker = f"DevMind-Approval: {attempt.approval_marker}"
    commit = GitHubApprovalCommit(
        sha="c" * 40,
        parent_shas=("a" * 40,),
        message=f"Apply change\n\n{marker}",
        path="src/main.py",
        blob_sha="b" * 40,
    )
    history = GitHubApprovalHistory(
        repository_full_name="owner/repo",
        branch="main",
        path="src/main.py",
        commits=(commit,),
        complete=True,
    )
    return attempt, repository, history


def test_reconciliation_requires_all_proof_fields(approval_evidence) -> None:
    attempt, repository, history = approval_evidence

    assert _verified_approval_commit(attempt, repository, history) == "c" * 40


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository_full_name", "owner/other"),
        ("branch", "release"),
        ("path", "src/other.py"),
        ("complete", False),
        ("commits", ()),
    ],
)
def test_reconciliation_rejects_mismatched_history_scope(
    approval_evidence,
    field: str,
    value: object,
) -> None:
    attempt, repository, history = approval_evidence

    assert (
        _verified_approval_commit(
            attempt,
            repository,
            replace(history, **{field: value}),
        )
        is None
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("message", "same file content but no approval marker"),
        ("parent_shas", ("d" * 40,)),
        ("path", "src/other.py"),
        ("blob_sha", "e" * 40),
        ("blob_sha", None),
        ("sha", "not-a-commit-sha"),
    ],
)
def test_reconciliation_rejects_invalid_commit_evidence(
    approval_evidence,
    field: str,
    value: object,
) -> None:
    attempt, repository, history = approval_evidence
    candidate = replace(history.commits[0], **{field: value})

    assert (
        _verified_approval_commit(
            attempt,
            repository,
            replace(history, commits=(candidate,)),
        )
        is None
    )


def test_reconciliation_rejects_repository_identity_mismatch(
    approval_evidence,
) -> None:
    attempt, repository, history = approval_evidence
    repository.full_name = "owner/other"

    assert _verified_approval_commit(attempt, repository, history) is None


def test_reconciliation_rejects_github_repository_id_mismatch(
    approval_evidence,
) -> None:
    attempt, repository, history = approval_evidence
    repository.github_repository_id = 456

    assert _verified_approval_commit(attempt, repository, history) is None
