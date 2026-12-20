"""Kiểm tra Kafka dạng dịch vụ trước khi pipeline chạy (thay kafka_init khi Kafka ở cloud).

    python check_topics.py create-topics.sh

Đọc danh sách topic và số partition từ chính create-topics.sh, nguồn duy nhất, rồi đối chiếu với broker: thiếu topic hoặc
ít partition hơn thì thoát 1. Không tự tạo topic: dịch vụ cloud tính phí theo topic và có giới hạn retention riêng
(docs/runbooks/cloud-deployment.md có lệnh tạo). Kết nối bằng cùng biến KAFKA_* với cầu nối.
"""
import re
import sys
from pathlib import Path
from typing import Dict, List

_CREATE = re.compile(r"^create\s+(\S+)\s+(\d+)\b", re.M)


def expected_topics(script: str) -> Dict[str, int]:
    topics = {name: int(partitions) for name, partitions in _CREATE.findall(script)}
    if not topics:
        raise ValueError("không đọc được topic nào từ create-topics.sh")
    return topics


def problems(expected: Dict[str, int], actual: Dict[str, int]) -> List[str]:
    found = []
    for name, partitions in expected.items():
        if name not in actual:
            found.append(f"thiếu topic {name} ({partitions} partition)")
        elif actual[name] < partitions:
            found.append(f"topic {name} có {actual[name]} partition, cần {partitions}")
    return found


def main(argv: List[str]) -> int:
    from confluent_kafka import KafkaError, KafkaException
    from confluent_kafka.admin import AdminClient

    from mqtt_bridge.config import from_env

    expected = expected_topics(Path(argv[1]).read_text(encoding="utf-8"))
    config = from_env()
    errors = []
    # librdkafka ghi một dòng log cho mỗi lần nối lại (3 lần/giây); lỗi đã có trong error_cb nên tắt log.
    client = AdminClient({"bootstrap.servers": config.kafka_bootstrap, "error_cb": errors.append, "log_level": 0,
                          **config.security_config()})
    metadata = None
    for _ in range(6):
        try:
            metadata = client.list_topics(timeout=5)
            break
        except KafkaException as exc:
            client.poll(0)  # lỗi đăng nhập/TLS chỉ tới qua error_cb; exc chỉ nói "transport failure"
            rejected = [err for err in errors if err.code() in (KafkaError._AUTHENTICATION, KafkaError._SSL)]
            reason = (rejected or errors or [exc])[-1]
            if rejected:  # sai mật khẩu hay chứng chỉ không tự hết khi chờ
                break
    if metadata is None:
        print(f"Không kết nối được Kafka {config.kafka_bootstrap}: {reason}", file=sys.stderr)
        return 1
    found = problems(expected, {name: len(topic.partitions) for name, topic in metadata.topics.items()})
    for line in found:
        print(f"Kafka {config.kafka_bootstrap}: {line}", file=sys.stderr)
    if found:
        return 1
    print(f"Kafka {config.kafka_bootstrap}: đủ {len(expected)} topic, nén {config.kafka_compression}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
