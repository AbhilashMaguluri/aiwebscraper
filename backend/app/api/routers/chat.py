from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.dependencies import ServiceContainer, get_container
from app.domain.schemas import ChatRequest, ChatResponse


router = APIRouter(prefix="/chat", tags=["chat"])


@router.post("", response_model=ChatResponse)
async def ask_question(
    request: ChatRequest,
    container: ServiceContainer = Depends(get_container),
):
    return await container.chat_service.ask(request)
