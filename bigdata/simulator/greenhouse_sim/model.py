"""Mô hình vi khí hậu nhà kính (docs/design/bigdata-design.md mục 4).

Mỗi zone có một trạng thái chung, nên các cảm biến trong zone tương quan với nhau
(ánh sáng → nhiệt độ → độ ẩm...). Mỗi nhà kính có một bồn nước dùng chung.
Đây là giá trị *thật* của môi trường; nhiễu đo do lớp cảm biến (simulation.py) cộng thêm.
Mọi ngẫu nhiên đi qua ``rng`` được truyền vào, nên cùng seed + cùng chuỗi thời gian cho cùng kết quả.
"""
import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List

# Hệ số khởi điểm theo thiết kế; hiệu chỉnh khi chạy thử nếu đường cong chưa hợp lý.
LIGHT_MAX_LUX = 9000.0            # có lưới che
CLOUD_MIN, CLOUD_MAX = 0.4, 1.0
CLOUD_SIGMA_PER_MIN = 0.03        # random walk của độ che mây
T_NIGHT, T_DAY = 22.0, 32.0
TAU_TEMPERATURE_S = 15 * 60
TAU_HUMIDITY_S = 10 * 60
HUMIDITY_IRRIGATION_BOOST = 8.0
SOIL_TEMPERATURE_MEAN = 26.0
SOIL_TEMPERATURE_AMPLITUDE = 0.4  # biên độ ~40% của không khí
TAU_SOIL_TEMPERATURE_S = 60 * 60  # trễ ~1 giờ
CO2_NIGHT, CO2_LIGHT_DROP = 720.0, 420.0
TAU_CO2_S = 30 * 60
K_ET_PER_HOUR = 1.5               # %/giờ bốc thoát hơi khi đủ sáng, 25 °C
R_PUMP_PER_MIN = 1.5              # %/phút khi bơm chạy (tưới 10 phút ≈ +15 %)
PH_MEAN, PH_STD, TAU_PH_S = 6.3, 0.15, 6 * 3600
PH_FERTILIZER_DROP = 0.1
EC_BASE, TAU_EC_S = 1.5, 2 * 86400
EC_FERTILIZER_STEP = 0.6
EC_LEACH_PER_MIN = 0.01
FERTILIZER_EVENTS_PER_DAY = 1 / 3
PUMP_FLOW_LPM = 8.0
TANK_CAPACITY_L = 1000.0
TANK_REFILL_START_PERCENT = 10.0
TANK_REFILL_LPM = 60.0


def _approach(current: float, target: float, dt: float, tau: float) -> float:
    """Hệ bậc nhất: tiến về ``target`` với hằng số thời gian ``tau``."""
    return target + (current - target) * math.exp(-dt / tau)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def sun_factor(local_time: datetime) -> float:
    """max(0, sin(π(h − 6)/12)): 0 ban đêm, 1 lúc 12:00 giờ địa phương."""
    hour = local_time.hour + local_time.minute / 60 + local_time.second / 3600
    return max(0.0, math.sin(math.pi * (hour - 6) / 12))


@dataclass
class ZoneState:
    greenhouse_id: str
    zone_id: str
    light_factor: float          # khác biệt vị trí/lưới che giữa các zone
    temperature_offset: float
    temperature: float
    humidity: float
    soil_moisture: float
    soil_temperature: float
    co2: float
    soil_ph: float
    soil_ec: float
    light: float = 0.0
    pump_on: bool = False
    water_flow: float = 0.0      # lưu lượng thật, L/min
    # Lỗi chèn (faults.py): ống tắc khi bơm chạy (không ra nước, không tưới) và rò khi bơm tắt (L/min, rút bồn).
    flow_blocked: bool = False
    leak_lpm: float = 0.0

    def value(self, sensor_type: str) -> float:
        return float(getattr(self, sensor_type))


@dataclass
class GreenhouseState:
    greenhouse_id: str
    zones: Dict[str, ZoneState]
    cloud: float
    tank_liters: float = TANK_CAPACITY_L
    tank_capacity: float = TANK_CAPACITY_L
    refilling: bool = False

    @property
    def water_level(self) -> float:
        return 100.0 * self.tank_liters / self.tank_capacity

    def value(self, sensor_type: str) -> float:
        if sensor_type != "water_level":
            raise KeyError(sensor_type)
        return self.water_level


class GreenhouseModel:
    def __init__(self, greenhouses: List[GreenhouseState], rng: random.Random,
                 tz_offset_hours: float = 7.0, auto_refill: bool = True):
        self.greenhouses = {gh.greenhouse_id: gh for gh in greenhouses}
        self.rng = rng
        self.tz_offset = timedelta(hours=tz_offset_hours)
        self.auto_refill = auto_refill

    @classmethod
    def _make_zone_state(cls, gh_id: str, zone_id: str, sun: float, cloud: float,
                         rng: random.Random) -> ZoneState:
        light_factor = rng.uniform(0.85, 1.0)
        offset = rng.uniform(-1.0, 1.0)
        ratio = sun * cloud * light_factor
        # Khởi tạo gần cân bằng của thời điểm bắt đầu để không có quá độ giả.
        temperature = T_NIGHT + (T_DAY - T_NIGHT) * ratio + offset
        return ZoneState(
            greenhouse_id=gh_id,
            zone_id=zone_id,
            light_factor=light_factor,
            temperature_offset=offset,
            temperature=temperature,
            humidity=_clamp(85 - 2.5 * (temperature - T_NIGHT), 20, 98),
            soil_moisture=rng.uniform(40, 65),
            soil_temperature=SOIL_TEMPERATURE_MEAN
            + SOIL_TEMPERATURE_AMPLITUDE * (temperature - SOIL_TEMPERATURE_MEAN),
            co2=CO2_NIGHT - CO2_LIGHT_DROP * ratio,
            soil_ph=_clamp(rng.gauss(PH_MEAN, 0.1), 5.8, 6.8),
            soil_ec=rng.uniform(1.2, 2.2),
            light=LIGHT_MAX_LUX * ratio,
        )

    @classmethod
    def create(cls, greenhouse_count: int, zones_per_greenhouse: int, rng: random.Random,
               start: datetime, tz_offset_hours: float = 7.0, auto_refill: bool = True) -> "GreenhouseModel":
        sun = sun_factor(start + timedelta(hours=tz_offset_hours))
        greenhouses = []
        for g in range(1, greenhouse_count + 1):
            gh_id = f"gh{g:02d}"
            cloud = rng.uniform(0.6, CLOUD_MAX)
            zones = {
                f"z{z}": cls._make_zone_state(gh_id, f"z{z}", sun, cloud, rng)
                for z in range(1, zones_per_greenhouse + 1)
            }
            greenhouses.append(GreenhouseState(gh_id, zones, cloud))
        return cls(greenhouses, rng, tz_offset_hours, auto_refill)

    def add_greenhouse(self, greenhouse_id: str, rng: random.Random) -> GreenhouseState:
        """Thêm nhà kính mới (bồn nước đầy, cloud ngẫu nhiên). Đã có thì trả bản hiện tại."""
        existing = self.greenhouses.get(greenhouse_id)
        if existing is not None:
            return existing
        cloud = rng.uniform(0.6, CLOUD_MAX)
        state = GreenhouseState(greenhouse_id, {}, cloud)
        self.greenhouses[greenhouse_id] = state
        return state

    def add_zone(self, greenhouse_id: str, zone_id: str, rng: random.Random, now: datetime) -> ZoneState:
        """Thêm zone mới vào nhà kính theo cân bằng vi khí hậu của `now` (tự tạo nhà kính nếu thiếu)."""
        gh = self.add_greenhouse(greenhouse_id, rng)
        existing = gh.zones.get(zone_id)
        if existing is not None:
            return existing
        sun = sun_factor(now + self.tz_offset)
        zone = self._make_zone_state(greenhouse_id, zone_id, sun, gh.cloud, rng)
        gh.zones[zone_id] = zone
        return zone

    def zone(self, greenhouse_id: str, zone_id: str) -> ZoneState:
        return self.greenhouses[greenhouse_id].zones[zone_id]

    def step(self, now: datetime, dt: float) -> None:
        """Tiến mô hình thêm ``dt`` giây, kết thúc tại ``now`` (UTC có timezone)."""
        if dt <= 0:
            return
        sun = sun_factor(now + self.tz_offset)
        for gh in self.greenhouses.values():
            self._step_greenhouse(gh, sun, dt)

    def _step_greenhouse(self, gh: GreenhouseState, sun: float, dt: float) -> None:
        rng = self.rng
        cloud = gh.cloud + rng.gauss(0, CLOUD_SIGMA_PER_MIN) * math.sqrt(dt / 60)
        if cloud > CLOUD_MAX:  # phản xạ tại biên để không dính ở biên
            cloud = 2 * CLOUD_MAX - cloud
        if cloud < CLOUD_MIN:
            cloud = 2 * CLOUD_MIN - cloud
        gh.cloud = _clamp(cloud, CLOUD_MIN, CLOUD_MAX)

        fertilizer_probability = FERTILIZER_EVENTS_PER_DAY * dt / 86400
        total_flow = 0.0
        for zone in gh.zones.values():
            zone.light = LIGHT_MAX_LUX * sun * gh.cloud * zone.light_factor
            ratio = zone.light / LIGHT_MAX_LUX

            t_target = T_NIGHT + (T_DAY - T_NIGHT) * ratio + zone.temperature_offset
            zone.temperature = _approach(zone.temperature, t_target, dt, TAU_TEMPERATURE_S)

            has_water = gh.tank_liters > 0
            pump_flow = PUMP_FLOW_LPM if zone.pump_on and has_water and not zone.flow_blocked else 0.0
            leak = zone.leak_lpm if not zone.pump_on and has_water else 0.0
            zone.water_flow = pump_flow + leak
            watering = pump_flow > 0  # nước rò chảy ra ngoài luống, không tính là tưới
            total_flow += zone.water_flow

            rh_target = 85 - 2.5 * (zone.temperature - T_NIGHT)
            if watering:
                rh_target += HUMIDITY_IRRIGATION_BOOST
            zone.humidity = _approach(zone.humidity, _clamp(rh_target, 20, 98), dt, TAU_HUMIDITY_S)

            evapotranspiration = K_ET_PER_HOUR * max(0.0, 1 + 0.04 * (zone.temperature - 25)) * ratio * dt / 3600
            irrigation = R_PUMP_PER_MIN * dt / 60 if watering else 0.0
            zone.soil_moisture = _clamp(zone.soil_moisture - evapotranspiration + irrigation, 0, 100)

            soil_t_target = SOIL_TEMPERATURE_MEAN + SOIL_TEMPERATURE_AMPLITUDE * (zone.temperature - SOIL_TEMPERATURE_MEAN)
            zone.soil_temperature = _approach(zone.soil_temperature, soil_t_target, dt, TAU_SOIL_TEMPERATURE_S)

            zone.co2 = _approach(zone.co2, CO2_NIGHT - CO2_LIGHT_DROP * ratio, dt, TAU_CO2_S)

            # pH: quá trình Ornstein–Uhlenbeck quanh 6,3 với độ lệch dừng ~0,15.
            zone.soil_ph += (PH_MEAN - zone.soil_ph) * dt / TAU_PH_S \
                + PH_STD * math.sqrt(2 * dt / TAU_PH_S) * rng.gauss(0, 1)

            zone.soil_ec = _approach(zone.soil_ec, EC_BASE, dt, TAU_EC_S)
            if watering:
                zone.soil_ec -= EC_LEACH_PER_MIN * dt / 60
            if rng.random() < fertilizer_probability:
                zone.soil_ec += EC_FERTILIZER_STEP
                zone.soil_ph -= PH_FERTILIZER_DROP
            zone.soil_ec = _clamp(zone.soil_ec, 0.2, 6.0)
            zone.soil_ph = _clamp(zone.soil_ph, 4.5, 8.5)

        gh.tank_liters = max(0.0, gh.tank_liters - total_flow * dt / 60)
        if self.auto_refill:
            if gh.water_level <= TANK_REFILL_START_PERCENT:
                gh.refilling = True
            if gh.refilling:
                gh.tank_liters = min(gh.tank_capacity, gh.tank_liters + TANK_REFILL_LPM * dt / 60)
                if gh.tank_liters >= gh.tank_capacity:
                    gh.refilling = False
