#!/usr/bin/env bash
# hdfs_init (ADR-0006): chờ HDFS ghi được, tạo cây thư mục lake theo packages/contracts/lake.json (`layout`).
# Idempotent: chạy lại không xóa, không đổi dữ liệu đã có; chỉ chown chính các thư mục gốc (không -R), nên vẫn nhanh
# khi lake đã lớn. Lỗi nào cũng thoát mã ≠ 0 để service phụ thuộc không khởi động.
set -euo pipefail

LAKE_ROOT="${LAKE_ROOT:-/iot}"
LAKE_OWNER="${LAKE_OWNER:-spark}"
WAIT_S="${HDFS_INIT_WAIT_S:-120}"
LAYOUT=(bronze silver gold models checkpoints backfills)

echo "hdfs_init: chờ namenode rời safe mode"
timeout "$WAIT_S" hdfs dfsadmin -safemode wait

echo "hdfs_init: chờ datanode đăng ký"
deadline=$((SECONDS + WAIT_S))
until [ "$(hdfs dfsadmin -report -live 2>/dev/null | grep -c '^Name:')" -ge 1 ]; do
  if [ "$SECONDS" -ge "$deadline" ]; then
    echo "hdfs_init: không có datanode nào sống sau ${WAIT_S} s" >&2
    exit 1
  fi
  sleep 2
done

dirs=("$LAKE_ROOT")
for name in "${LAYOUT[@]}"; do
  dirs+=("$LAKE_ROOT/$name")
done
hdfs dfs -mkdir -p "${dirs[@]}"
hdfs dfs -chown "$LAKE_OWNER" "${dirs[@]}"
hdfs dfs -chmod 755 "${dirs[@]}"

# Ghi thử một block bằng chính user của Spark: kiểm tra quyền và đường tới datanode, không chỉ namenode.
probe="$LAKE_ROOT/.hdfs_init_probe"
echo "ok $(date -u +%FT%TZ)" | HADOOP_USER_NAME="$LAKE_OWNER" hdfs dfs -put -f - "$probe"
HADOOP_USER_NAME="$LAKE_OWNER" hdfs dfs -cat "$probe" > /dev/null
HADOOP_USER_NAME="$LAKE_OWNER" hdfs dfs -rm -skipTrash "$probe" > /dev/null

hdfs dfs -ls "$LAKE_ROOT"
echo "hdfs_init: xong, $LAKE_ROOT thuộc $LAKE_OWNER, ghi thử block OK"
