import React from "react";
import { Info } from "lucide-react";
import PageHeader from "../../components/PageHeader";

const About = () => {
  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Giới thiệu SmartWater"
        icon={Info}
        description="Hệ thống giám sát và điều khiển tưới tiêu thông minh cho nhà kính."
      />
      <div className="space-y-4 rounded-xl border border-border bg-surface p-6 leading-relaxed text-ink-muted">
        <p>
          SmartWater hỗ trợ theo dõi dữ liệu cảm biến nhà kính theo thời gian thực, phát hiện bất thường và điều khiển
          tưới tiêu an toàn dựa trên ngưỡng cảm biến và lịch trình tự động.
        </p>
        <p>
          Hệ thống kết nối pipeline Big Data (MQTT, Kafka, Spark Streaming, Redis, Cassandra, HDFS) để cung cấp dữ
          liệu nhất quán, biểu đồ lịch sử và cảnh báo vận hành.
        </p>
        <p>
          Liên hệ hỗ trợ:{" "}
          <a
            href="mailto:info@smartwater.com"
            className="font-semibold text-accent-700 hover:underline"
          >
            info@smartwater.com
          </a>
        </p>
      </div>
    </div>
  );
};

export default About;
