# syntax=docker/dockerfile:1
# HDFS local (ADR-0006): namenode, datanode và job hdfs_init dùng chung image này.
# apache/hadoop:3.4.2 là image chính thức của Apache (CentOS 7, Java 8, ~3,5 GB); chỉ thêm cấu hình và script.
FROM apache/hadoop:3.4.2

COPY core-site.xml hdfs-site.xml /opt/hadoop/etc/hadoop/
COPY --chmod=755 entrypoint.sh init-lake.sh /opt/lake/

ENTRYPOINT ["/usr/local/bin/dumb-init", "--", "/opt/lake/entrypoint.sh"]
