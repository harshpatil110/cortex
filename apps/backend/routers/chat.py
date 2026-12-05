from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from middleware.auth import get_current_user
from services.rag_service import rag_service

router = APIRouter(prefix="/api/chat", tags=["chat"])


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=20000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    messages: list[HistoryMessage] = Field(default_factory=list, max_length=50)
    user_message: str = Field(min_length=1, max_length=10000)


@router.post("")
@router.post("/")
async def chat_endpoint(req: ChatRequest, user_id: str = Depends(get_current_user)):
    if not user_id:
        raise HTTPException(status_code=401, detail="User ID not found in token")

    return StreamingResponse(
        rag_service.stream_chat(
            user_id, [m.model_dump() for m in req.messages], req.user_message
        ),
        media_type="text/event-stream",
    )
