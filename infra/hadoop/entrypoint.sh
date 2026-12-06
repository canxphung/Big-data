#!/usr/bin/env bash
# Entrypoint của image da_cnpm_242-hadoop (ADR-0006): namenode | datanode | init.
# Thay /opt/starter.sh của apache/hadoop: không dùng envtoconf, cấu hình nằm sẵn trong core-site.xml/hdfs-site.xml.
set -euo pipefail

role="${1:-}"

own_data() {
  # Named volume mới do Docker tạo thuộc root; daemon chạy bằng user hadoop.
  if [ "$(stat -c %U /data)" != hadoop ]; then
    sudo chown hadoop:users /data
  fi
}

case "$role" in
  namenode)
    own_data
    # Chỉ format khi chưa từng format. Có VERSION là đã có namespace: không bao giờ format lại.
    if [ ! -f /data/namenode/current/VERSION ]; then
      echo "namenode: /data/namenode chưa có namespace, format với clusterId ${HDFS_CLUSTER_ID:?}"
      hdfs namenode -format -nonInteractive -clusterid "$HDFS_CLUSTER_ID"
    fi
    exec hdfs namenode
    ;;
  datanode)
    own_data
    exec hdfs datanode
    ;;
  init)
    exec /opt/lake/init-lake.sh
    ;;
  *)
    exec "$@"
    ;;
esac
