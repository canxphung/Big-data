import React from "react";
import { Info } from "lucide-react";
import Header from "../../components/Header";
import Footer from "../../components/Footer";
import Sidebar from "../../components/Sidebar";
import PageHeader from "../../components/PageHeader";

const About = () => {
  return (
    <div className="flex min-h-screen bg-surface-muted">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header />
        <main className="flex-grow container mx-auto max-w-3xl px-4 sm:px-6 py-8">
          <PageHeader
            title="Giới thiệu SmartWater"
            icon={Info}
            description="Hệ thống giám sát và điều khiển tưới tiêu thông minh cho nhà kính."
          />
          <div className="bg-surface rounded-xl border border-border p-6 space-y-4 text-ink-muted leading-relaxed">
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
                className="text-brand-600 hover:underline font-medium"
              >
                info@smartwater.com
              </a>
            </p>
          </div>
        </main>
        <Footer />
      </div>
    </div>
  );
};

export default About;
