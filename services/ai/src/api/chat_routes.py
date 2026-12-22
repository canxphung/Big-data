from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from src.api.dependencies import get_service
from src.core.greenhouse_ai_service import GreenhouseAIService

router = APIRouter()


class ChatMessage(BaseModel):
    text: str
    greenhouse_id: Optional[str] = "gh01"
    zone_id: Optional[str] = "z1"
    user_id: Optional[str] = None
    timestamp: Optional[str] = None


class ChatResponse(BaseModel):
    text: str
    intent: str
    greenhouse_id: str
    zone_id: Optional[str] = None
    entities: Dict[str, Any] = Field(default_factory=dict)
    sensor_context: Dict[str, Any] = Field(default_factory=dict)
    advisories: List[Dict[str, Any]] = Field(default_factory=list)
    recommendation_id: Optional[str] = None
    actions_taken: List[str] = Field(default_factory=list)
    source: str = "local_model"
    timestamp: str


@router.post("/message", response_model=ChatResponse)
async def process_message(
    message: ChatMessage,
    request: Request,
    service: GreenhouseAIService = Depends(get_service),
):
    if not message.text or not message.text.strip():
        raise HTTPException(status_code=400, detail="Message text cannot be empty")

    result = await service.process_user_message(
        message_text=message.text,
        user_id=message.user_id,
        greenhouse_id=message.greenhouse_id,
        zone_id=message.zone_id,
        auth_header=request.headers.get("Authorization"),
    )

    return {
        "text": result["response"],
        "intent": result["intent"],
        "greenhouse_id": result["greenhouse_id"],
        "zone_id": result.get("zone_id"),
        "entities": result.get("entities", {}),
        "sensor_context": result.get("sensor_context", {}),
        "advisories": result.get("advisories", []),
        "recommendation_id": result.get("recommendation_id"),
        "actions_taken": result.get("actions_taken", []),
        "source": result.get("source", "local_model"),
        "timestamp": result["timestamp"],
    }
