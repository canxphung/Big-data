// src/pages/AI/AdvancedAnalytics.jsx
import React, { useState, useEffect } from 'react';
import Header from '../../components/Header';
import Footer from '../../components/Footer';
import Sidebar from '../../components/Sidebar';
import PageHeader from '../../components/PageHeader';
import aiAnalyticsService from '../../utils/aiAnalyticsService'; // Import updated service
import NotificationToast from '../../components/NotificationToast';
import { TrendingUp, BarChart3, Filter, AlertCircle, Info } from 'lucide-react'; // Changed BarChart to BarChart3 for variety
import SensorChart from '../../components/SensorChart';
import { CHART_SERIES } from '../../utils/chartTheme';
import Loading from '../../components/Loading'; // Import Loading component

const AdvancedAnalytics = () => {
  const [selectedAnalysisType, setSelectedAnalysisType] = useState('prediction'); // 'prediction', 'correlation'
  const [chartDisplayData, setChartDisplayData] = useState({ labels: [], values: [] }); // For SensorChart
  const [analysisTextResult, setAnalysisTextResult] = useState('');
  const [isLoadingAnalytics, setIsLoadingAnalytics] = useState(true);
  const [filterStartDate, setFilterStartDate] = useState(''); // YYYY-MM-DD
  const [filterEndDate, setFilterEndDate] = useState('');   // YYYY-MM-DD
  const [currentErrorMessage, setCurrentErrorMessage] = useState('');
  const [notification, setNotification] = useState({ show: false, message: "", type: "success" });

  const showToast = (message, type = "success") => {
    setNotification({ show: true, message, type, onClose: () => setNotification(p=>({...p, show: false})) });
  };

  // Main data fetching function for selected analysis type
  const fetchTypedAnalyticsData = async (type, start, end) => {
    setIsLoadingAnalytics(true);
    setCurrentErrorMessage(''); // Clear previous error
    setChartDisplayData({ labels: [], values: [] }); // Clear chart before new fetch
    setAnalysisTextResult('');

    try {
      // This will call the (currently placeholder) getAnalyticsChartData in the service
      // It expects response: { success, data: { chart: {labels, values}, text }, error? }
      const result = await aiAnalyticsService.getAnalyticsChartData(type, { startDate: start, endDate: end });
      
      if (result.success && result.data) {
        setChartDisplayData(result.data.chart || { labels: [], values: [] });
        setAnalysisTextResult(result.data.text || `Không có phân tích văn bản cho loại ${type}.`);
        showToast(`Tải phân tích "${type}" thành công!`, "success");
      } else {
        setCurrentErrorMessage(result.error || `Không thể tải dữ liệu phân tích cho "${type}".`);
        showToast(result.error || `Lỗi tải phân tích "${type}".`, "error");
      }
    } catch (error) { // Catch unexpected errors
      console.error(`Error fetching typed analytics data (${type}):`, error);
      const msg = `Lỗi hệ thống khi tải phân tích "${type}".`;
      setCurrentErrorMessage(msg);
      showToast(msg, "error");
    } finally {
      setIsLoadingAnalytics(false);
    }
  };

  useEffect(() => {
    // Fetch initial data for the default 'prediction' type
    fetchTypedAnalyticsData(selectedAnalysisType, filterStartDate, filterEndDate);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedAnalysisType]); // Re-fetch when selectedAnalysisType changes. Filters are applied via button.

  const handleApplyFilters = () => {
    fetchTypedAnalyticsData(selectedAnalysisType, filterStartDate, filterEndDate);
  };
  
  const getChartTitle = () => {
      if(selectedAnalysisType === 'prediction') return "Biểu đồ Dự đoán Xu hướng";
      if(selectedAnalysisType === 'correlation') return "Biểu đồ Phân tích Tương quan";
      return "Biểu đồ Phân tích";
  }

  return (
    <div className="flex min-h-screen bg-surface-muted">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header />
        {notification.show && notification.onClose && (
          <NotificationToast message={notification.message} type={notification.type} onClose={notification.onClose} />
        )}
        <main className="flex-grow container mx-auto max-w-full p-4 sm:p-6">
          <PageHeader
            title="Phân tích nâng cao & dự đoán AI"
            icon={TrendingUp}
            description="Xem biểu đồ xu hướng dự đoán và phân tích tương quan từ dịch vụ AI."
          />

          <div className="mb-6 bg-surface p-4 sm:p-6 rounded-xl shadow-sm border border-border">
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
                <div role="tablist" aria-label="Loại phân tích AI" className="flex border-b border-border">
                    <button
                    type="button"
                    role="tab"
                    aria-selected={selectedAnalysisType === 'prediction'}
                    className={`px-3 sm:px-4 py-2.5 font-medium text-sm sm:text-base border-b-2 transition-colors flex items-center whitespace-nowrap ${selectedAnalysisType === 'prediction' ? 'text-brand-700 border-brand-600' : 'text-ink-subtle hover:text-ink border-transparent hover:border-border-strong'}`}
                    onClick={() => setSelectedAnalysisType('prediction')} >
                    <TrendingUp className="inline-block w-4 h-4 sm:w-5 sm:h-5 mr-2" aria-hidden="true" /> Dự đoán
                    </button>
                    <button
                    type="button"
                    role="tab"
                    aria-selected={selectedAnalysisType === 'correlation'}
                    className={`px-3 sm:px-4 py-2.5 font-medium text-sm sm:text-base border-b-2 transition-colors flex items-center whitespace-nowrap ${selectedAnalysisType === 'correlation' ? 'text-brand-700 border-brand-600' : 'text-ink-subtle hover:text-ink border-transparent hover:border-border-strong'}`}
                    onClick={() => setSelectedAnalysisType('correlation')} >
                    <BarChart3 className="inline-block w-4 h-4 sm:w-5 sm:h-5 mr-2" aria-hidden="true" /> Tương quan
                    </button>
                </div>
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 sm:gap-3 text-sm">
                    <Filter className="w-5 h-5 text-ink-subtle hidden sm:block shrink-0" aria-hidden="true" />
                    <label htmlFor="startDate" className="font-medium text-ink sm:sr-only">Từ ngày</label>
                    <input type="date" id="startDate" aria-label="Từ ngày" value={filterStartDate} onChange={(e) => setFilterStartDate(e.target.value)} className="border border-border-strong p-2 rounded-md focus:ring-2 focus:ring-brand-500"/>
                    <label htmlFor="endDate" className="font-medium text-ink sm:sr-only">Đến ngày</label>
                    <input type="date" id="endDate" aria-label="Đến ngày" value={filterEndDate} onChange={(e) => setFilterEndDate(e.target.value)} className="border border-border-strong p-2 rounded-md focus:ring-2 focus:ring-brand-500"/>
                    <button type="button" onClick={handleApplyFilters} disabled={isLoadingAnalytics}
                        className="w-full sm:w-auto px-4 py-2 bg-brand-600 text-white rounded-md hover:bg-brand-700 transition text-sm disabled:opacity-70">
                        Áp dụng
                    </button>
                </div>
            </div>
          </div>


          {isLoadingAnalytics ? (
            <Loading />
          ) : currentErrorMessage ? (
             <div className="bg-red-50 p-6 rounded-lg shadow-md text-center border border-red-200">
                <AlertCircle className="w-12 h-12 text-red-500 mx-auto mb-3"/>
                <h3 className="text-lg font-semibold text-red-700">Lỗi tải dữ liệu phân tích</h3>
                <p className="text-red-600 mt-1">{currentErrorMessage}</p>
             </div>
          ) : (
            <div className="grid grid-cols-1 lg:grid-cols-5 gap-6">
              <div className="lg:col-span-3 bg-white p-4 sm:p-6 rounded-xl shadow-xl border border-gray-200">
                {/* <h2 className="text-lg sm:text-xl font-semibold mb-4 text-gray-700">{getChartTitle()}</h2> */}
                {chartDisplayData && chartDisplayData.labels && chartDisplayData.labels.length > 0 ? (
                  <SensorChart
                    title={getChartTitle()} // Passed title to SensorChart
                    chartData={chartDisplayData} // {labels, values}
                    yAxisLabel={selectedAnalysisType === 'prediction' ? 'Giá trị Dự đoán' : (selectedAnalysisType === 'correlation' ? 'Hệ số Tương quan' : 'Giá trị')}
                    lineColor={selectedAnalysisType === 'prediction' ? CHART_SERIES.prediction : CHART_SERIES.correlation}
                  />
                ) : (
                  <div className="h-72 md:h-80 flex flex-col items-center justify-center text-gray-500">
                    <Info size={32} className="mb-2 text-gray-400"/>
                    <p>Không có dữ liệu biểu đồ cho loại phân tích này.</p>
                  </div>
                )}
              </div>

              <div className="lg:col-span-2 bg-white p-6 rounded-xl shadow-xl border border-gray-200">
                <h2 className="text-lg sm:text-xl font-semibold mb-4 text-gray-700">Diễn giải Kết quả Phân tích</h2>
                <div className="text-gray-700 text-sm leading-relaxed whitespace-pre-wrap prose prose-sm max-w-none">
                  {analysisTextResult || "Chọn loại phân tích và áp dụng bộ lọc để xem kết quả chi tiết."}
                </div>
              </div>
            </div>
          )}
        </main>
        <Footer />
      </div>
    </div>
  );
};

export default AdvancedAnalytics;