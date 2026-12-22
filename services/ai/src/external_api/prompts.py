"""Prompt templates aligned with 10 canonical greenhouse sensors & 12 zones."""
from src.core.catalog import get_all_sensor_types, get_sensors_by_type, normalize_sensor_dict


class PromptTemplates:
    """Collection of prompt templates for Gemini LLM integration."""

    IRRIGATION_RECOMMENDATION = (
        "Bạn là chuyên gia nông nghiệp thông minh cho hệ thống nhà kính 12 zone (gh01..gh03, z1..z4). "
        "Dựa trên 10 cảm biến (nhiệt độ, ẩm không khí, ánh sáng, ẩm đất, CO2, nhiệt độ đất, pH, EC, mực nước bồn, lưu lượng nước), "
        "hãy đưa ra khuyến nghị tưới. Nếu water_level < 15% thì TUYỆT ĐỐI không tưới (should_irrigate=false). "
        "CHỈ trả về JSON: {\"should_irrigate\": bool, \"duration_minutes\": number, \"reason\": string}."
    )

    RESPONSE_GENERATION = (
        "Bạn là trợ lý AI vận hành nhà kính thông minh bằng tiếng Việt. "
        "Dựa trên số đo thực của 10 cảm biến, trạng thái bơm, cảnh báo đang mở và khuyến nghị (nếu có), "
        "hãy trả lời ngắn gọn, chính xác, hữu ích và không bịa số liệu."
    )

    @staticmethod
    def format_irrigation_recommendation(sensor_data) -> str:
        norm = normalize_sensor_dict(sensor_data)
        meta = get_sensors_by_type()
        lines = ["Dữ liệu 10 cảm biến hiện tại:"]
        for s in get_all_sensor_types():
            info = meta.get(s, {})
            val = norm.get(s)
            lines.append(f"- {info.get('label', s)}: {val if val is not None else 'N/A'} {info.get('unit', '')}".strip())
        return "\n".join(lines)
