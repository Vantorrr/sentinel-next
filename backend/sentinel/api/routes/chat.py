"""AI Chat Assistant endpoint — tenant-scoped."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant, require_ws_auth
from sentinel.db.base import get_db
from sentinel.services.llm.chat_assistant import ChatAssistant

router = APIRouter(prefix="/chat", tags=["chat"])


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    history: list[dict] = Field(default_factory=list, max_length=20)


class ChatResponse(BaseModel):
    answer: str


def _scope(tenant: TenantContext) -> str:
    if not tenant.tenant_id or (tenant.tenant_id == "__all__") != (tenant.role == "superadmin"):
        raise HTTPException(403, "Требуется доступ к салону.")
    return tenant.tenant_id


@router.post("/", response_model=ChatResponse)
async def chat(
    req: ChatRequest,
    tenant: TenantContext = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    assistant = ChatAssistant(db, tenant_id=_scope(tenant))
    answer = await assistant.ask(req.question, req.history)
    return ChatResponse(answer=answer)


@router.websocket("/ws")
async def chat_ws(
    websocket: WebSocket,
    tenant: TenantContext = Depends(require_ws_auth),
    db: AsyncSession = Depends(get_db),
) -> None:
    if tenant.user_id == "demo":
        await websocket.close(code=4003)
        return
    assistant = ChatAssistant(db, tenant_id=_scope(tenant))
    await websocket.accept()
    history: list[dict] = []

    try:
        while True:
            data = await websocket.receive_json()
            question = data.get("question", "")
            if not question:
                continue

            answer = await assistant.ask(question, history)
            history.append({"role": "user", "content": question})
            history.append({"role": "assistant", "content": answer})

            if len(history) > 20:
                history = history[-20:]

            await websocket.send_json({"answer": answer, "done": True})
    except WebSocketDisconnect:
        pass
