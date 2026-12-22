FROM python:3.11-slim

WORKDIR /app

# Cài đặt các dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Catalog lấy từ nguồn chuẩn packages/contracts qua build context phụ `contracts` (compose additional_contexts).
COPY --from=contracts sensor_catalog.json /app/contracts/sensor_catalog.json

# Copy source code
COPY . .

# Tạo thư mục logs và data mặc định
RUN mkdir -p logs data/models data/cache

# Set environment
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    SENSOR_CATALOG_PATH=/app/contracts/sensor_catalog.json

# Expose port
EXPOSE 8080

# Command to run
CMD ["python", "main.py", "--mode", "api"]
