FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENSOR_CATALOG_PATH=/app/contracts/sensor_catalog.json

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Catalog lấy từ nguồn chuẩn packages/contracts qua build context phụ `contracts` (compose additional_contexts).
COPY --from=contracts sensor_catalog.json /app/contracts/sensor_catalog.json
COPY greenhouse_sim/ /app/greenhouse_sim/

# /data: trạng thái lệnh bơm bền qua restart (SIM_STATE_FILE); volume mới nhận quyền của thư mục này.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sim \
    && mkdir -p /data && chown sim /data
USER sim

ENTRYPOINT ["python", "-m", "greenhouse_sim"]
