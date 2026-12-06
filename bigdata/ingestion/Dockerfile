FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENSOR_CATALOG_PATH=/app/contracts/sensor_catalog.json

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Catalog lấy từ nguồn chuẩn packages/contracts qua build context phụ `contracts` (compose additional_contexts).
COPY --from=contracts sensor_catalog.json /app/contracts/sensor_catalog.json
COPY mqtt_bridge/ /app/mqtt_bridge/
# Công cụ backfill (python -m mqtt_bridge.backfill) sinh dữ liệu bằng chính simulator (build context phụ `simulator`).
COPY --from=simulator greenhouse_sim/ /app/greenhouse_sim/

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin bridge
USER bridge

EXPOSE 9108
ENTRYPOINT ["python", "-m", "mqtt_bridge"]
