import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from src.api.dependencies import get_service
from src.core.greenhouse_ai_service import GreenhouseAIService

logger = logging.getLogger(__name__)
router = APIRouter()


class PlantInfo(BaseModel):
    type: str
    name: Optional[str] = None
    stage: Optional[str] = None


class ZoneInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: Optional[str] = None
    zone_id: Optional[str] = None
    name: Optional[str] = None
    plant_types: List[str] = Field(default_factory=lambda: ["tomato"])
    soil_moisture: Optional[float] = None
    location: Optional[str] = None


class RecommendationRequest(BaseModel):
    greenhouse_id: str = Field("gh01", description="Mã nhà kính (gh01..gh03)")
    zone_id: Optional[str] = Field("z1", description="Mã zone (z1..z4 hoặc 'all'/None)")
    plant_types: List[str] = Field(default_factory=lambda: ["tomato"], description="Danh sách loại cây")
    zones: Optional[List[ZoneInfo]] = Field(None, description="Danh sách thông tin vùng tưới")
    priority: str = Field("normal", description="Mức ưu tiên (normal, high, low)")
    auto_send: bool = Field(False, description="Tự động gửi sang Core Operations")


class WaterSavings(BaseModel):
    saved_water_liters: float
    saved_percentage: float
    current_water_usage: float
    optimized_water_usage: float


class ZoneRecommendation(BaseModel):
    greenhouse_id: Optional[str] = None
    zone_id: str
    name: Optional[str] = None
    should_irrigate: bool
    blocked_reason: Optional[str] = None
    duration_minutes: float
    recommended_water_liters: Optional[float] = None
    status_summary: Optional[str] = None
    irrigation_time: Optional[str] = None
    irrigation_datetime: Optional[str] = None
    plant_types: List[str] = Field(default_factory=list)
    soil_moisture: Optional[float] = None
    advisories: List[Dict[str, Any]] = Field(default_factory=list)
    reason: Optional[str] = None


class RecommendationResponse(BaseModel):
    id: str
    timestamp: str
    greenhouse_id: str = "gh01"
    zone_id: Optional[str] = None
    plant_types: List[str] = Field(default_factory=list)
    should_irrigate: bool
    blocked_reason: Optional[str] = None
    confidence: float = 0.0
    zones: List[ZoneRecommendation] = Field(default_factory=list)
    duration_minutes: float = 0.0
    irrigation_time: Optional[str] = None
    irrigation_datetime: Optional[str] = None
    soil_moisture: Optional[float] = None
    water_level: Optional[float] = None
    sensor_snapshot: Dict[str, Any] = Field(default_factory=dict)
    advisories: List[Dict[str, Any]] = Field(default_factory=list)
    reason: str
    water_savings: Optional[WaterSavings] = None
    status: str
    sent_to_core: bool
    core_command_id: Optional[str] = None


class HistoricalRecommendation(BaseModel):
    id: str
    timestamp: str
    greenhouse_id: str = "gh01"
    zone_id: Optional[str] = None
    status: str
    sent_to_core: bool = False
    core_command_id: Optional[str] = None
    recommendation: Dict[str, Any]
    water_savings: Optional[WaterSavings] = None
    result: Optional[Dict[str, Any]] = None


@router.post("/create", response_model=RecommendationResponse)
async def create_recommendation(
    req: RecommendationRequest,
    request: Request,
    service: GreenhouseAIService = Depends(get_service),
):
    try:
        return await service.create_irrigation_recommendation(
            plant_types=req.plant_types,
            zones=req.zones,
            priority=req.priority,
            auto_send=req.auto_send,
            greenhouse_id=req.greenhouse_id,
            zone_id=req.zone_id,
            auth_header=request.headers.get("Authorization"),
        )
    except Exception as exc:
        logger.error(f"Error creating recommendation: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/history", response_model=List[HistoricalRecommendation])
async def get_recommendation_history(
    gh: Optional[str] = Query(None),
    zone: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=200),
    days: int = Query(30, ge=1, le=365),
    service: GreenhouseAIService = Depends(get_service),
):
    try:
        return await service.get_recommendation_history(limit=limit, days=days, gh=gh, zone=zone)
    except Exception as exc:
        logger.error(f"Error getting recommendation history: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/optimize/schedule", response_model=Dict[str, Any])
async def get_optimized_schedule(
    request: Request,
    days: Optional[int] = Query(None, ge=1, le=90),
    analysis_period_days: Optional[int] = Query(None, ge=1, le=90),
    gh: str = Query("gh01"),
    zone: Optional[str] = Query("z1"),
    plant_type: str = Query("tomato"),
    service: GreenhouseAIService = Depends(get_service),
):
    eff_days = analysis_period_days if analysis_period_days is not None else (days if days is not None else 14)
    try:
        return await service.get_optimized_irrigation_schedule(
            days=eff_days,
            gh=gh,
            zone=zone,
            plant_type=plant_type,
            auth_header=request.headers.get("Authorization"),
        )
    except Exception as exc:
        logger.error(f"Error creating optimized schedule: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/{recommendation_id}", response_model=RecommendationResponse)
async def get_recommendation(
    recommendation_id: str = Path(..., description="ID của khuyến nghị"),
    service: GreenhouseAIService = Depends(get_service),
):
    recommendation = await service.get_recommendation_by_id(recommendation_id)
    if not recommendation:
        raise HTTPException(status_code=404, detail=f"Recommendation {recommendation_id} not found")
    return recommendation


@router.post("/{recommendation_id}/send", response_model=Dict[str, Any])
async def send_recommendation_to_core(
    request: Request,
    recommendation_id: str = Path(..., description="ID của khuyến nghị"),
    priority: str = Query("normal", description="Mức ưu tiên (normal, high, low)"),
    service: GreenhouseAIService = Depends(get_service),
):
    result = await service.send_recommendation_to_core(
        recommendation_id=recommendation_id,
        priority=priority,
        auth_header=request.headers.get("Authorization"),
    )
    if result.get("not_found"):
        raise HTTPException(status_code=404, detail=result.get("message", "Recommendation not found"))
    return result
