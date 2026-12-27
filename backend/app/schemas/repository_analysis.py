from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RepositoryAnalysisRequest(BaseModel):
    max_files: int = Field(default=25, ge=1, le=50)


class AnalysisFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    severity: Literal["critical", "high", "medium", "low", "info"]
    description: str = Field(min_length=1, max_length=3000)
    file_path: str | None = Field(default=None, max_length=1024)
    line_number: int | None = Field(default=None, ge=1)
    evidence: str | None = Field(default=None, max_length=2000)
    recommendation: str = Field(min_length=1, max_length=3000)
    confidence: float = Field(ge=0, le=1)


class ImprovementRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    priority: Literal["high", "medium", "low"]
    description: str = Field(min_length=1, max_length=3000)


class RepositoryAnalysisResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_summary: str = Field(min_length=1, max_length=8000)
    technologies: list[str] = Field(max_length=50)
    bugs: list[AnalysisFinding] = Field(max_length=100)
    security_issues: list[AnalysisFinding] = Field(max_length=100)
    performance_issues: list[AnalysisFinding] = Field(max_length=100)
    code_quality: list[AnalysisFinding] = Field(max_length=100)
    recommendations: list[ImprovementRecommendation] = Field(max_length=100)
    overall_score: int = Field(ge=0, le=100)


class RepositoryAnalysisResponse(RepositoryAnalysisResult):
    repository_id: UUID
    files_analyzed: int = Field(ge=0, le=50)
    files_omitted: int = Field(ge=0)
    omitted_files: list[str] = Field(max_length=5000)
