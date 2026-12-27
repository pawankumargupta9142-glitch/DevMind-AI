from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.repository_analysis import AnalysisFinding


class CodeFixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1, max_length=1024)
    finding_title: str = Field(min_length=1, max_length=200)
    severity: Literal["critical", "high", "medium", "low", "info"]
    finding_description: str = Field(min_length=1, max_length=3000)
    recommendation: str = Field(min_length=1, max_length=3000)
    evidence: str | None = Field(default=None, max_length=2000)
    line_number: int | None = Field(default=None, ge=1)
    confidence: float = Field(ge=0, le=1)

    def to_finding(self) -> AnalysisFinding:
        return AnalysisFinding(
            title=self.finding_title,
            severity=self.severity,
            description=self.finding_description,
            recommendation=self.recommendation,
            evidence=self.evidence,
            line_number=self.line_number,
            file_path=self.file_path,
            confidence=self.confidence,
        )


class CodeFixResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggested_code: str = Field(min_length=1, max_length=32_768)
    explanation: str = Field(min_length=1, max_length=4000)


class CodeFixResponse(BaseModel):
    repository_id: UUID
    file_path: str
    related_finding_title: str
    original_code: str
    suggested_code: str
    explanation: str
    related_files: list[str] = Field(default_factory=list, max_length=4)
    omitted_related_files: list[str] = Field(default_factory=list, max_length=100)
    context_warnings: list[str] = Field(default_factory=list, max_length=20)


class CodeDiffPreviewResponse(BaseModel):
    preview_id: UUID
    repository_id: UUID
    branch: str
    file_path: str
    related_finding_title: str
    original_code: str
    suggested_code: str
    explanation: str
    diff: str
    added_lines: list[str]
    removed_lines: list[str]
    related_files: list[str]
    omitted_related_files: list[str]
    context_warnings: list[str]
    status: Literal["pending"]
    created_at: datetime
    expires_at: datetime


class CodeFixApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commit_message: str = Field(min_length=1, max_length=200)

    @field_validator("commit_message")
    @classmethod
    def validate_commit_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Commit message cannot be blank")
        return normalized


class CodeFixApprovalResponse(BaseModel):
    preview_id: UUID
    repository_id: UUID
    file_path: str
    status: Literal["approved"]
    commit_sha: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    branch: str


class CodeFixReconciliationResponse(BaseModel):
    preview_id: UUID
    repository_id: UUID
    status: Literal["approved", "manual_review"]
    commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{40}$")
