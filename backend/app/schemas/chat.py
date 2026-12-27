from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatRequest(BaseModel):
    conversation_id: UUID | None = None
    message: str = Field(min_length=1, max_length=20_000)

    @field_validator("message")
    @classmethod
    def reject_blank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message must not be blank")
        return value


class CodeTaskRequest(BaseModel):
    conversation_id: UUID | None = None
    code: str = Field(min_length=1, max_length=30_000)
    language: str = Field(default="unspecified", min_length=1, max_length=50)
    instructions: str | None = Field(default=None, max_length=10_000)

    @field_validator("code")
    @classmethod
    def reject_blank_code(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Code must not be blank")
        return value


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime


class ChatResponse(BaseModel):
    conversation_id: UUID
    message: MessageResponse


class ConversationHistoryResponse(BaseModel):
    conversation_id: UUID
    title: str
    messages: list[MessageResponse]
