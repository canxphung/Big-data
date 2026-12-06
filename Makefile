MODE ?= bigdata
# BuildKit mặc định gắn provenance attestation (có timestamp) vào image, nên mỗi lần build ra digest mới dù nội dung y
# hệt và `compose up --build` tạo lại mọi container: simulator restart, Spark Q4 mở device_silent giả. Tắt để chỉ
# service thực sự đổi mới bị tạo lại.
export BUILDX_NO_DEFAULT_ATTESTATIONS ?= 1
AI ?= 0
PIPELINE ?= 0
SERVER ?= 0
COMPOSE = docker compose -f compose.yaml $(if $(filter legacy,$(MODE)),-f infra/compose/legacy.yaml) $(if $(filter 1,$(SERVER)),-f infra/compose/server.yaml) --profile $(MODE) $(if $(filter 1,$(AI)),--profile ai) $(if $(filter 1,$(PIPELINE)),--profile pipeline)

.PHONY: help bootstrap test-contracts test-unit test-bigdata test-spark test-integration test-gateway test-all build up down config smoke logs batch verify-bronze verify-archive backfill backfill-b2 b3

help:
	@echo "Available commands:"
	@echo "  make bootstrap       - Create local .env files from .env.example if missing"
	@echo "  make test-contracts  - Run contract & catalog invariant tests"
	@echo "  make test-unit       - Run offline unit tests"
	@echo "  make test-bigdata    - Run simulator/pipeline unit tests (no broker needed)"
	@echo "  make test-spark      - Build the Spark image and run Spark transform tests inside it"
	@echo "  make test-integration - Live tests; skipped unless REDIS_TEST_URL points at a throwaway Redis"
	@echo "  make test-gateway    - Run API Gateway Go unit tests"
	@echo "  make test-all        - Run all offline test suites"
	@echo "  make config          - Validate selected Compose mode (bigdata/legacy/tools/pipeline)"
	@echo "  make build           - Build selected images"
	@echo "  make up              - Build and start healthy services (MODE=bigdata, AI=0, PIPELINE=0, SERVER=0)"
	@echo "                         SERVER=1: chỉ Caddy mở 80/443 với HTTPS cho DOMAIN (xem docs/runbooks/server-deployment.md)"
	@echo "  make smoke           - Build/test an isolated stack, including Redis recovery"
	@echo "  make logs            - Follow selected stack logs"
	@echo "  make batch JOB=daily DATE=YYYY-MM-DD - Chạy lại B1 daily stats cho một ngày địa phương (cần stack pipeline)"
	@echo "  make batch JOB=compact DATE=YYYY-MM-DD [FORCE=1] - Chạy lại B0 bronze → silver cho một ngày UTC"
	@echo "  make batch JOB=anomaly DATE=YYYY-MM-DD - Chạy lại B2 feature/tương quan/bất thường + đánh giá cho một ngày địa phương"
	@echo "  make verify-bronze LAST=50000 - Đối chiếu Q1 bronze với Kafka theo offset, đo file/byte (cần stack pipeline)"
	@echo "  make verify-archive [RUN_ID=...] - Đối chiếu Q6 (ground truth, lịch sử tưới) với Kafka và nhãn với bronze cảm biến"
	@echo "  make backfill RUN_ID=bf-1d START=YYYY-MM-DD [DAYS=1 GREENHOUSES= ZONES= SEED=42 FAULTS=on]"
	@echo "                       - Sinh lịch sử vào topic backfill.<run_id>.*, nạp vào /iot/backfills/<run_id> (bronze, silver), đối chiếu manifest"
	@echo "  make backfill-b2 RUN_ID=... - B2 cho mọi ngày của lượt backfill, báo cáo precision/recall gộp"
	@echo "  make b3 RUN_ID=... | make b3 [TO=yesterday WINDOW=14] - B3 dự báo độ ẩm đất 30 phút, so persistence/LR/RF/GBT"
	@echo "  make down            - Stop local Docker Compose services"

bootstrap:
	./scripts/bootstrap.sh

test-contracts:
	python3 -m unittest discover -s tests/contracts -v

test-unit:
	python3 -m unittest discover -s tests/unit -v

test-bigdata:
	python3 -m unittest discover -s bigdata/tests -v

test-spark:
	docker compose -f compose.yaml --profile pipeline build spark_streaming
	docker run --rm -v "$(CURDIR)":/repo:ro -w /repo da_cnpm_242-spark:local \
		python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v

test-integration:
	python3 -m unittest discover -s tests/integration -v

test-gateway:
	cd services/api-gateway && go test ./... -count=1

test-all: test-contracts test-unit test-bigdata test-gateway

config:
	$(COMPOSE) config -q

build:
	$(COMPOSE) build

up:
	$(COMPOSE) up -d --build --wait --wait-timeout 180

down:
	docker compose -f compose.yaml --profile '*' down --remove-orphans

smoke:
	python3 scripts/smoke_stack.py

logs:
	$(COMPOSE) logs -f --tail=100

JOB ?= daily
DATE ?= yesterday
FORCE ?= 0
BATCH_SCRIPT = $(if $(filter compact,$(JOB)),compact_and_clean.py,$(if $(filter anomaly,$(JOB)),correlation_anomaly.py,daily_stats.py))
batch:
	@case "$(JOB)" in daily|compact|anomaly) ;; *) echo "JOB: daily (B1), compact (B0) hoặc anomaly (B2)"; exit 2;; esac
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_batch \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g /opt/app/batch/$(BATCH_SCRIPT) --date $(DATE) \
		$(if $(filter 1,$(FORCE)),$(if $(filter compact,$(JOB)),--force))

LAST ?= 50000
verify-bronze:
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_bronze \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g /opt/app/streaming/verify_q1.py --last $(LAST)

verify-archive:
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_bronze \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g /opt/app/streaming/verify_q6.py \
		$(if $(RUN_ID),--run-id $(RUN_ID))

# Backfill (ADR-0011): sinh theo giờ mô phỏng → Kafka backfill.<run_id>.* → Spark nạp vào /iot/backfills/<run_id>.
DAYS ?= 1
SEED ?= 42
FAULTS ?= on
backfill:
	@test -n "$(RUN_ID)" && test -n "$(START)" || { echo "cần RUN_ID=... START=YYYY-MM-DD (ngày địa phương)"; exit 2; }
	docker compose -f compose.yaml --profile backfill run --rm --no-deps backfill --run-id $(RUN_ID) --start $(START) \
		--days $(DAYS) --seed $(SEED) --faults $(FAULTS) $(if $(GREENHOUSES),--greenhouses $(GREENHOUSES)) \
		$(if $(ZONES),--zones $(ZONES))
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_batch \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g /opt/app/batch/backfill_ingest.py --run-id $(RUN_ID)

backfill-b2:
	@test -n "$(RUN_ID)" || { echo "cần RUN_ID=..."; exit 2; }
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_batch \
		python3 /opt/app/batch/correlation_anomaly.py --backfill $(RUN_ID)

# B3 (ADR-0012): chạy tay hoặc hằng tuần; lượt backfill (mọi ngày của lượt) hoặc WINDOW ngày silver realtime tới TO.
# SerialGC: cấu trúc của G1 tốn thêm ~117 MB ngoài heap, đủ đẩy RAM đỉnh của RF sâu 12 sát giới hạn 2 GB.
WINDOW ?= 14
TO ?= yesterday
b3:
	docker compose -f compose.yaml --profile pipeline run --rm --no-deps spark_batch \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g --driver-java-options '-XX:+UseSerialGC' \
		/opt/app/batch/train_soil_moisture.py \
		$(if $(RUN_ID),--backfill $(RUN_ID),--to $(TO) --days $(WINDOW))
