MODE ?= bigdata
# BuildKit mặc định gắn provenance attestation (có timestamp) vào image, nên mỗi lần build ra digest mới dù nội dung y
# hệt và `compose up --build` tạo lại mọi container: simulator restart, Spark Q4 mở device_silent giả. Tắt để chỉ
# service thực sự đổi mới bị tạo lại.
export BUILDX_NO_DEFAULT_ATTESTATIONS ?= 1
AI ?= 0
# Web chỉ có 3 trang AI khi bật profile ai; ai_service tắt thì các trang đó chỉ báo lỗi. AI là công tắc duy nhất.
export VITE_AI_ENABLED := $(if $(filter 1,$(AI)),true,false)
PIPELINE ?= 0
SERVER ?= 0
# MONITORING=1: thêm Prometheus + Grafana + cAdvisor + node_exporter (profile monitoring, docs/runbooks/monitoring.md).
MONITORING ?= 0
DEV_SMALL ?= 0
# CLOUD: phần nào dùng dịch vụ cloud thay container local (docs/runbooks/cloud-deployment.md). 0 = không, 1 = tất cả, hoặc
# liệt kê, ví dụ CLOUD=lake hay CLOUD=lake,redis. Địa chỉ và thông tin đăng nhập nằm trong .env.
CLOUD ?= 0
CLOUD_PARTS = lake kafka cassandra redis mongo
comma := ,
CLOUD_ON := $(if $(filter 1,$(CLOUD)),$(CLOUD_PARTS),$(filter-out 0,$(subst $(comma), ,$(CLOUD))))
ifneq ($(filter-out $(CLOUD_PARTS),$(CLOUD_ON)),)
$(error CLOUD không hợp lệ: $(filter-out $(CLOUD_PARTS),$(CLOUD_ON)). Dùng 0, 1 hoặc danh sách gồm: $(CLOUD_PARTS))
endif
ifeq ($(AI)$(filter redis,$(CLOUD_ON)),1redis)
$(error AI=1 chưa chạy được với CLOUD=redis: AI Service chỉ nối được Redis local)
endif
# Lệnh chạy job một lần (batch, verify) cũng phải mang overlay cloud: compose.yaml chỉ biết container local.
CLOUD_FILES = $(foreach part,$(CLOUD_ON),-f infra/compose/cloud-$(part).yaml)
COMPOSE = docker compose -f compose.yaml $(CLOUD_FILES) $(if $(filter 1,$(DEV_SMALL)),-f infra/compose/dev-small.yaml) $(if $(filter 1,$(SERVER)),-f infra/compose/server.yaml) --profile $(MODE) $(if $(filter 1,$(AI)),--profile ai) $(if $(filter 1,$(PIPELINE)),--profile pipeline) $(if $(filter 1,$(MONITORING)),--profile monitoring)

.PHONY: cloud-check help bootstrap doctor manifest test-contracts test-unit test-bigdata test-spark test-integration test-core-scripts test-live test-gateway test-all build up down config smoke fault-downlink fault-matrix bench logs batch verify-bronze verify-archive backfill backfill-b2 b3 rerun-day batch-status intel-lab-data uscrn-data replay-intel-lab replay-intel-lab-stop agc-data replay-agc replay-agc-stop env-push env-pull env-check

help:
	@echo "Available commands:"
	@echo "  make bootstrap       - Create local .env files from .env.example if missing"
	@echo "  make env-push|env-pull|env-check [INFISICAL_ENV=dev|staging|prod ONLY=root,auth FORCE=1]"
	@echo "                       - Lưu/kéo/so các file .env với Infisical (scripts/infisical_env.py)"
	@echo "  make doctor          - Check runtime, required env via Compose, ports, disk and live endpoints"
	@echo "  make manifest        - Capture Python/Node/Go/Spark/Java/Scala, images and connector hashes"
	@echo "  make test-contracts  - Run contract & catalog invariant tests"
	@echo "  make test-unit       - Run offline unit tests"
	@echo "  make test-bigdata    - Run simulator/pipeline unit tests (no broker needed)"
	@echo "  make test-spark      - Build the Spark image and run Spark transform tests inside it"
	@echo "  make test-integration - Integration tests; skipped unless REDIS_TEST_URL points at a throwaway Redis"
	@echo "  make test-core-scripts - Offline core assertions; cloud/API/live tests remain skipped"
	@echo "  make test-live       - Cloud/API tests against a live stack (pump also needs RUN_PUMP_LIVE_TESTS=1)"
	@echo "  make fault-downlink - Crash after MQTT PUBACK before Kafka commit in an isolated Compose project"
	@echo "  make fault-matrix [CASE=ALL|F1..F11] [RUN_ID=...] - Run fault matrix on isolated Compose project"
	@echo "  make bench [EXPERIMENT=ALL|E1|E2|E3|E4] [RUN_ID=...] - Run benchmark suite E1-E4"
	@echo "  make test-gateway    - Run API Gateway Go unit tests"
	@echo "  make test-all        - Run all offline test suites"
	@echo "  make config          - Validate selected Compose mode (bigdata/tools/pipeline)"
	@echo "  make build           - Build selected images"
	@echo "  make up              - Build and start healthy services (MODE=bigdata, AI=0, PIPELINE=0, SERVER=0)"
	@echo "                         SERVER=1: chỉ Caddy mở 80/443 với HTTPS cho DOMAIN (xem docs/runbooks/server-deployment.md)"
	@echo "                         MONITORING=1: Prometheus + Grafana ở localhost:3001/grafana/, hoặc https://DOMAIN/grafana/ khi SERVER=1"
	@echo "                         CLOUD=1 hoặc CLOUD=lake,kafka,cassandra,redis,mongo: dùng dịch vụ cloud (docs/runbooks/cloud-deployment.md)"
	@echo "  make cloud-check CLOUD=... - Thử từng dịch vụ cloud trước khi make up (phần cassandra có tạo keyspace/bảng nếu chưa có)"
	@echo "  make smoke           - Build/test an isolated stack, including Redis recovery"
	@echo "  make logs            - Follow selected stack logs"
	@echo "  make batch JOB=daily DATE=YYYY-MM-DD - Chạy lại B1 daily stats cho một ngày địa phương (cần stack pipeline)"
	@echo "  make batch JOB=compact DATE=YYYY-MM-DD [FORCE=1] - Chạy lại B0 bronze → silver cho một ngày UTC"
	@echo "  make batch JOB=anomaly DATE=YYYY-MM-DD - Chạy lại B2 feature/tương quan/bất thường + đánh giá cho một ngày địa phương"
	@echo "  make batch JOB=retention - Xóa partition quá BRONZE_RETENTION_DAYS/SILVER_RETENTION_DAYS qua khóa batch"
	@echo "  make rerun-day DATE=YYYY-MM-DD [FORCE=1 JOBS=b0,b1,b2] - Chạy lại một ngày địa phương theo DAG B0 → B1 → B2"
	@echo "  make batch-status    - Khóa batch, trạng thái scheduler, chu kỳ cuối, lịch sử job"
	@echo "                         (mọi job batch chạy tay đi qua khóa chung với scheduler, ADR-0013)"
	@echo "  make verify-bronze LAST=50000 - Đối chiếu Q1 bronze với Kafka theo offset, đo file/byte (cần stack pipeline)"
	@echo "  make verify-archive [RUN_ID=...] - Đối chiếu Q6 (ground truth, lịch sử tưới) với Kafka và nhãn với bronze cảm biến"
	@echo "  make backfill RUN_ID=bf-1d START=YYYY-MM-DD [DAYS=1 GREENHOUSES= ZONES= SEED=42 FAULTS=on]"
	@echo "                       - Sinh lịch sử vào topic backfill.<run_id>.*, nạp vào /iot/backfills/<run_id> (bronze, silver), đối chiếu manifest"
	@echo "  make backfill-b2 RUN_ID=... - B2 cho mọi ngày của lượt backfill, báo cáo precision/recall gộp"
	@echo "  make intel-lab-data - Tải data.txt.gz của Intel Berkeley Lab vào .cache/datasets/intel_lab (kiểm sha256)"
	@echo "  make replay-intel-lab [SPEED=6 MOTES=31,29,...|all FROM=2004-03-01 TO_TIME=...] - Phát Intel Lab qua MQTT"
	@echo "                       (source=replay, gh11-gh13; cần stack pipeline đang chạy). Dừng: make replay-intel-lab-stop"
	@echo "  make agc-data        - Tải Autonomous Greenhouse Challenge 2019 (WUR, CC0) vào .cache/datasets/agc2019 (kiểm sha256, giải nén)"
	@echo "  make replay-agc [SPEED=60 COMPARTMENTS=Reference,AICU,... FROM=2020-03-01 TO_TIME=...] - Phát AGC 2019 qua MQTT"
	@echo "                       (source=replay, 6 khoang → gh21/z1-z4 + gh22/z1-z2; cần stack pipeline). Dừng: make replay-agc-stop"
	@echo "  make uscrn-data YEARS=2024[,2023] - Tải số đo 5 phút của trạm khí hậu NOAA USCRN cho phép đo E8 (scripts/bench_batch.py)"
	@echo "  make b3 RUN_ID=... | make b3 [TO=yesterday WINDOW=14] - B3 dự báo độ ẩm đất 30 phút, so persistence/LR/RF/GBT"
	@echo "  make down            - Stop local Docker Compose services"

bootstrap:
	./scripts/bootstrap.sh

# Infisical là nơi lưu chuẩn của các file .env (scripts/infisical_env.py). Đăng nhập: INFISICAL_TOKEN, machine identity
# trong INFISICAL_CREDENTIALS (mặc định ~/.config/greenhouse/infisical.env, chmod 600), hoặc phiên `infisical login`.
INFISICAL_ENV ?= dev
INFISICAL_ARGS = --env $(INFISICAL_ENV) $(if $(ONLY),--only $(ONLY)) $(if $(filter 1,$(FORCE)),--force)
env-push:
	python3 scripts/infisical_env.py push $(INFISICAL_ARGS)

env-pull:
	python3 scripts/infisical_env.py pull $(INFISICAL_ARGS)

env-check:
	python3 scripts/infisical_env.py check --env $(INFISICAL_ENV) $(if $(ONLY),--only $(ONLY))

doctor:
	python3 scripts/doctor.py --mode $(MODE)

manifest:
	python3 scripts/capture_versions.py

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

test-core-scripts:
	PYTHONPATH=services/core-operations python3 -m unittest discover -s services/core-operations/test -v

test-live:
	RUN_LIVE_TESTS=1 PYTHONPATH=services/core-operations python3 -m unittest discover -s services/core-operations/test -v

test-gateway:
	cd services/api-gateway && go test ./... -count=1

test-all: test-contracts test-unit test-bigdata test-core-scripts test-gateway

config:
	$(COMPOSE) config -q

build:
	$(COMPOSE) build

up:
	$(COMPOSE) up -d --build --wait --wait-timeout 180

# Chạy đúng các bước kiểm tra mà `make up` chờ, không khởi động phần còn lại của stack.
cloud-check:
	@test -n "$(CLOUD_ON)" || { echo "cần CLOUD=1 hoặc CLOUD=lake,kafka,cassandra,redis,mongo"; exit 2; }
	$(if $(filter lake,$(CLOUD_ON)),$(COMPOSE) build spark_streaming)
	$(if $(filter kafka,$(CLOUD_ON)),$(COMPOSE) build mqtt_bridge)
	$(if $(filter cassandra redis,$(CLOUD_ON)),$(COMPOSE) build data_processor)
	$(if $(filter mongo,$(CLOUD_ON)),$(COMPOSE) build user_auth_service)
	$(if $(filter lake,$(CLOUD_ON)),$(COMPOSE) run --rm --no-deps hdfs_init)
	$(if $(filter kafka,$(CLOUD_ON)),$(COMPOSE) run --rm --no-deps kafka_init)
	$(if $(filter cassandra,$(CLOUD_ON)),$(COMPOSE) run --rm --no-deps cassandra_init)
	$(if $(filter redis,$(CLOUD_ON)),$(COMPOSE) run --rm --no-deps data_processor python -m src.infrastructure.database.redis_check)
	$(if $(filter mongo,$(CLOUD_ON)),$(COMPOSE) run --rm --no-deps user_auth_service node src/infrastructure/database/check-cloud.js)

down:
	docker compose -f compose.yaml --profile '*' down --remove-orphans

smoke:
	python3 scripts/smoke_stack.py

fault-downlink:
	python3 scripts/fault_downlink.py --no-build

CASE ?= ALL
RUN_ID ?=
fault-matrix:
	python3 scripts/fault_matrix.py --no-build --case $(CASE) $(if $(RUN_ID),--run-id $(RUN_ID))

EXPERIMENT ?= ALL
bench:
	python3 scripts/bench.py --no-build --experiment $(EXPERIMENT) $(if $(RUN_ID),--run-id $(RUN_ID)) $(BENCH_ARGS)

logs:
	$(COMPOSE) logs -f --tail=100

# Job batch chạy tay (ADR-0013): container riêng của service spark_batch, cùng volume batch_state với scheduler; lệnh
# chạy qua `scheduler.py run`, chờ khóa batch nếu scheduler hay job khác đang chạy.
BATCH_RUN = docker compose -f compose.yaml $(CLOUD_FILES) --profile pipeline run --rm --no-deps spark_batch
LOCKED = python3 /opt/app/batch/scheduler.py run --name
SUBMIT = /opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g
JOB ?= daily
DATE ?= yesterday
FORCE ?= 0
BATCH_SCRIPT = $(if $(filter compact,$(JOB)),compact_and_clean.py,$(if $(filter anomaly,$(JOB)),correlation_anomaly.py,$(if $(filter retention,$(JOB)),retention.py,daily_stats.py)))
batch:
	@case "$(JOB)" in daily|compact|anomaly|retention) ;; *) echo "JOB: daily (B1), compact (B0), anomaly (B2) hoặc retention"; exit 2;; esac
	$(BATCH_RUN) $(LOCKED) $(JOB) -- $(SUBMIT) /opt/app/batch/$(BATCH_SCRIPT) \
		$(if $(filter retention,$(JOB)),,--date $(DATE)) \
		$(if $(filter 1,$(FORCE)),$(if $(filter compact,$(JOB)),--force))

rerun-day:
	$(BATCH_RUN) python3 /opt/app/batch/scheduler.py run-day $(DATE) $(if $(filter 1,$(FORCE)),--force) \
		$(if $(JOBS),--jobs $(JOBS))

batch-status:
	$(BATCH_RUN) python3 /opt/app/batch/scheduler.py status

LAST ?= 50000
verify-bronze:
	docker compose -f compose.yaml $(CLOUD_FILES) --profile pipeline run --rm --no-deps spark_bronze \
		/opt/spark/bin/spark-submit --master 'local[2]' --driver-memory 1g /opt/app/streaming/verify_q1.py --last $(LAST)

verify-archive:
	docker compose -f compose.yaml $(CLOUD_FILES) --profile pipeline run --rm --no-deps spark_bronze \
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
	$(BATCH_RUN) $(LOCKED) backfill-ingest -- $(SUBMIT) /opt/app/batch/backfill_ingest.py --run-id $(RUN_ID)

backfill-b2:
	@test -n "$(RUN_ID)" || { echo "cần RUN_ID=..."; exit 2; }
	$(BATCH_RUN) $(LOCKED) backfill-b2 -- python3 /opt/app/batch/correlation_anomaly.py --backfill $(RUN_ID)

# Replay Intel Berkeley Lab (bigdata/simulator/greenhouse_sim/intel_lab.py): tải dữ liệu (kiểm sha256) rồi phát qua
# MQTT như thiết bị, source=replay. Cần stack pipeline; mặc định gh11–gh13 chạy song song simulator gh01–gh03.
REPLAY_COMPOSE = docker compose -f compose.yaml --profile pipeline --profile replay
intel-lab-data:
	python3 scripts/fetch_intel_lab.py --dest .cache/datasets/intel_lab

# USCRN (NOAA): số đo thật ngoài trời, ~2,2 GB gốc (~245 MB .gz) mỗi năm, chỉ để đo quy mô nhánh lô (E8).
uscrn-data:
	@test -n "$(YEARS)" || { echo "cần YEARS=2024 hoặc YEARS=2022,2023,2024"; exit 2; }
	python3 scripts/fetch_uscrn.py --years $(YEARS) --dest .cache/datasets/uscrn

replay-intel-lab: intel-lab-data
	$(REPLAY_COMPOSE) build simulator
	REPLAY_SPEED=$(or $(SPEED),$(REPLAY_SPEED),6) REPLAY_MOTES=$(MOTES) REPLAY_FROM=$(FROM) REPLAY_TO=$(TO_TIME) \
		$(REPLAY_COMPOSE) up -d --no-deps --force-recreate replay_intel_lab
	@echo "Theo dõi: $(REPLAY_COMPOSE) logs -f replay_intel_lab   Dừng: make replay-intel-lab-stop"

replay-intel-lab-stop:
	$(REPLAY_COMPOSE) stop replay_intel_lab

# Replay Autonomous Greenhouse Challenge 2019 (bigdata/simulator/greenhouse_sim/agc2019.py): 6 khoang nhà kính thật,
# 8/10 cảm biến của catalog. Giải nén .7z cần bsdtar (libarchive-tools) hoặc 7z trên máy chạy make.
agc-data:
	python3 scripts/fetch_agc2019.py --dest .cache/datasets/agc2019

replay-agc: agc-data
	$(REPLAY_COMPOSE) build simulator
	AGC_SPEED=$(or $(SPEED),60) AGC_COMPARTMENTS=$(COMPARTMENTS) AGC_FROM=$(FROM) AGC_TO=$(TO_TIME) \
		$(REPLAY_COMPOSE) up -d --no-deps --force-recreate replay_agc
	@echo "Theo dõi: $(REPLAY_COMPOSE) logs -f replay_agc   Dừng: make replay-agc-stop"

replay-agc-stop:
	$(REPLAY_COMPOSE) stop replay_agc

# B3 (ADR-0012): scheduler chạy hằng tuần trên lake realtime; chạy tay trên lượt backfill (mọi ngày của lượt) hoặc
# WINDOW ngày silver realtime tới TO. SerialGC: cấu trúc của G1 tốn thêm ~117 MB ngoài heap, đủ đẩy RAM đỉnh của RF
# sâu 12 sát giới hạn 2 GB.
WINDOW ?= 14
TO ?= yesterday
b3:
	$(BATCH_RUN) $(LOCKED) b3 -- $(SUBMIT) --driver-java-options '-XX:+UseSerialGC' \
		/opt/app/batch/train_soil_moisture.py \
		$(if $(RUN_ID),--backfill $(RUN_ID),--to $(TO) --days $(WINDOW))
