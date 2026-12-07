# syntax=docker/dockerfile:1
# Spark 3.5.7 (Scala 2.12, Java 11, Python 3.10) + connector Kafka/Cassandra, chạy các streaming query và job
# batch trong bigdata/spark (service spark_streaming và spark_batch dùng chung image). Build qua compose:
# context ./infra/spark, additional_contexts `app` (bigdata/spark) và `contracts` (packages/contracts). Cần BuildKit.
FROM spark:3.5.7-python3

USER root
ARG MAVEN_REPO=https://repo1.maven.org/maven2
COPY connectors.txt /tmp/connectors.txt
RUN set -eu; \
    grep -Ev '^(#|$)' /tmp/connectors.txt | while read -r sha path; do \
      jar="/opt/spark/jars/$(basename "$path")"; \
      curl -fsSL --retry 3 -o "$jar" "$MAVEN_REPO/$path"; \
      echo "$sha  $jar" | sha256sum -c -; \
    done; \
    rm /tmp/connectors.txt

COPY --from=app requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Checkpoint và trạng thái batch (khóa, lịch sử, ADR-0013) nằm trên volume; tạo sẵn với chủ là spark để volume mới
# mang đúng quyền.
RUN mkdir -p /checkpoints /var/lib/batch /opt/app/contracts && chown spark:spark /checkpoints /var/lib/batch
COPY --from=contracts sensor_catalog.json lake.json /opt/app/contracts/
COPY --from=app common /opt/app/common
COPY --from=app streaming /opt/app/streaming
COPY --from=app batch /opt/app/batch

ENV PYTHONPATH=/opt/app:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.7-src.zip \
    SENSOR_CATALOG_PATH=/opt/app/contracts/sensor_catalog.json \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER spark
WORKDIR /opt/app
# 4 query (Q2, Q3, Q4, Q5) trong một ứng dụng: 4 luồng xử lý; Q4 chạy thêm Python worker cho pandas.
CMD ["/opt/spark/bin/spark-submit", "--master", "local[4]", "--driver-memory", "1536m", \
     "/opt/app/streaming/stream_processor.py"]
