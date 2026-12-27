from typing import Annotated

from fastapi import Depends

from app.core.config import get_settings
from app.services.ai_service import AIService, AISettings


def get_ai_service() -> AIService:
    settings = get_settings()
    return AIService(
        AISettings(
            provider=settings.ai_provider,
            api_key=(
                settings.ai_api_key.get_secret_value()
                if settings.ai_api_key
                else None
            ),
            base_url=settings.ai_base_url,
            model=settings.ai_model,
            timeout_seconds=settings.ai_timeout_seconds,
        )
    )


AIServiceDependency = Annotated[AIService, Depends(get_ai_service)]
