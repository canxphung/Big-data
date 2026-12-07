// pages/Schedule/Schedule.jsx
import React, { useState, useEffect } from "react";
import Header from "../../components/Header";
import Footer from "../../components/Footer";
import Sidebar from "../../components/Sidebar";
import PageHeader from "../../components/PageHeader";
import { ScheduleProvider } from "../../contexts/ScheduleContext";
import { useSchedule } from "../../contexts/scheduleContextStore";
import { CalendarDays, Clock, PlusCircle, RefreshCw, Pencil, Trash2 } from 'lucide-react';
import NotificationToast from "../../components/NotificationToast";

const daysOfWeekMap = [
  { value: "monday", label: "T2" }, { value: "tuesday", label: "T3" },
  { value: "wednesday", label: "T4" }, { value: "thursday", label: "T5" },
  { value: "friday", label: "T6" }, { value: "saturday", label: "T7" },
  { value: "sunday", label: "CN" },
];

const ScheduleContent = () => {
  const {
    events, history, loading, error, addSchedule, deleteSchedule, updateSchedule, fetchSchedules
  } = useSchedule();
  
  const [isEditing, setIsEditing] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const initialFormData = {
    title: "",
    days_of_week: [],
    start_time: "",
    duration_minutes: "5",
    active: true,
    description: ""
  };
  const [formData, setFormData] = useState(initialFormData);
  const [formErrors, setFormErrors] = useState({});
  const [notification, setNotification] = useState({ show: false, message: "", type: "info" });

  const showToast = (message, type = "info") => {
    setNotification({ show: true, message, type, onClose: () => setNotification(p => ({...p, show: false})) });
  };

  useEffect(() => {
    if (error) {
      showToast(`Lỗi: ${error}`, "error");
    }
  }, [error]);

  const validateForm = () => {
    const errors = {};
    if (!formData.title.trim()) errors.title = "Tên sự kiện không được để trống.";
    if (formData.days_of_week.length === 0) errors.days_of_week = "Vui lòng chọn ít nhất một ngày.";
    if (!formData.start_time) errors.start_time = "Thời gian bắt đầu không được để trống.";
    const durationNum = parseInt(formData.duration_minutes);
    if (isNaN(durationNum) || durationNum <= 0) errors.duration_minutes = "Thời lượng phải là số dương.";
    else if (durationNum > 120) errors.duration_minutes = "Thời lượng không nên quá 2 tiếng (120 phút).";
    setFormErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleFormInputChange = (e) => {
    const { name, value, type, checked } = e.target;
    if (type === 'checkbox' && name === 'day_toggle') {
        setFormData(prev => ({
            ...prev,
            days_of_week: checked 
                ? [...prev.days_of_week, value]
                : prev.days_of_week.filter(day => day !== value)
        }));
    } else if (type === 'checkbox' && name === 'active'){
         setFormData(prev => ({ ...prev, active: checked }));
    } else {
        setFormData(prev => ({ ...prev, [name]: value }));
    }
  };

  const handleSubmitEvent = async (e) => {
    e.preventDefault();
    if (!validateForm()) return;

    const payload = {
      ...formData,
      duration_seconds: parseInt(formData.duration_minutes) * 60,
    };

    setNotification({show: false, message: ""});
    const result = isEditing
      ? await updateSchedule(editingId, payload)
      : await addSchedule(payload);

    if (result.success) {
      showToast(result.message || (isEditing ? "Lịch trình đã được cập nhật!" : "Lịch trình đã được thêm!"), "success");
      setFormData(initialFormData);
      setIsEditing(false);
      setEditingId(null);
      setFormErrors({});
    } else {
      showToast(result.message || (isEditing ? "Lỗi cập nhật lịch trình." : "Lỗi thêm lịch trình."), "error");
    }
  };

  const handleEditEvent = (eventToEdit) => {
    setIsEditing(true);
    setEditingId(eventToEdit.id);
    setFormData({
      title: eventToEdit.name,
      days_of_week: eventToEdit.days || [],
      start_time: eventToEdit.start_time || "",
      duration_minutes: eventToEdit.duration_seconds ? (eventToEdit.duration_seconds / 60).toString() : "5",
      active: typeof eventToEdit.active === 'boolean' ? eventToEdit.active : true,
      description: eventToEdit.description || ""
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleDeleteEvent = async (id) => {
    if (window.confirm("Bạn có chắc chắn muốn xoá lịch trình này không?")) {
      setNotification({show: false, message: ""});
      const result = await deleteSchedule(id);
      showToast(result.message || (result.success ? "Đã xoá lịch trình!" : "Lỗi khi xoá."), result.success ? "success" : "error");
    }
  };
  
  const handleCancelEdit = () => {
    setIsEditing(false);
    setEditingId(null);
    setFormData(initialFormData);
    setFormErrors({});
  };

  if (loading && events.length === 0 && history.length === 0) {
    return (
      <div className="flex min-h-screen bg-surface-muted">
        <Sidebar />
        <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
          <Header />
          <div className="flex justify-center items-center flex-grow p-6" role="status" aria-live="polite">
            <div className="animate-spin rounded-full h-10 w-10 border-t-2 border-b-2 border-brand-600" />
            <span className="ml-3 text-base font-medium text-ink-muted">Đang tải dữ liệu lịch trình...</span>
          </div>
          <Footer />
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen bg-surface-muted">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 ml-0 md:ml-64">
        <Header />
         {notification.show && notification.onClose && (
          <NotificationToast
            message={notification.message}
            type={notification.type}
            onClose={notification.onClose}
          />
        )}
        <main className="flex-grow container mx-auto max-w-full px-4 sm:px-6 lg:px-8 py-6">
          <PageHeader
            title="Lịch tưới cây"
            icon={CalendarDays}
            description="Quản lý và theo dõi lịch trình tưới tự động của bạn."
          />

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {/* Form Section - Col 1 */}
            <div className="lg:col-span-1 bg-surface shadow-sm border border-border rounded-2xl p-5 sm:p-6 self-start">
              <h2 className="text-lg sm:text-xl font-semibold mb-5 text-ink border-b border-border pb-3 flex items-center gap-2">
                {isEditing ? <Pencil size={18} className="text-brand-600" aria-hidden="true" /> : <PlusCircle size={18} className="text-brand-600" aria-hidden="true" />}
                <span>{isEditing ? "Chỉnh sửa lịch trình" : "Thêm lịch trình mới"}</span>
              </h2>
              <form onSubmit={handleSubmitEvent} className="space-y-4 text-sm">
                <div>
                  <label htmlFor="title" className="block font-medium text-ink mb-1">Tên lịch trình <span className="text-status-critical">*</span></label>
                  <input type="text" name="title" id="title" value={formData.title} onChange={handleFormInputChange}
                    className="w-full p-2.5 border border-border-strong rounded-lg focus:ring-2 focus:ring-brand-500" placeholder="VD: Tưới rau buổi sáng" />
                  {formErrors.title && <p className="text-status-critical-text text-xs mt-1">{formErrors.title}</p>}
                </div>

                <fieldset>
                  <legend className="block font-medium text-ink mb-1.5">Ngày trong tuần <span className="text-status-critical">*</span></legend>
                  <div className="grid grid-cols-4 gap-2">
                    {daysOfWeekMap.map(day => (
                      <label key={day.value} htmlFor={`day_${day.value}`} className={`flex items-center justify-center gap-1.5 min-h-[38px] p-1.5 border rounded-md cursor-pointer text-xs sm:text-sm hover:bg-brand-50 ${formData.days_of_week.includes(day.value) ? 'bg-brand-100 border-brand-500 ring-1 ring-brand-500 font-medium' : 'border-border-strong'}`}>
                        <input type="checkbox" id={`day_${day.value}`} name="day_toggle" value={day.value}
                               checked={formData.days_of_week.includes(day.value)} onChange={handleFormInputChange}
                               className="h-3.5 w-3.5 text-brand-600 border-border-strong rounded focus:ring-brand-500" />
                        <span>{day.label}</span>
                      </label>
                    ))}
                  </div>
                   {formErrors.days_of_week && <p className="text-status-critical-text text-xs mt-1">{formErrors.days_of_week}</p>}
                </fieldset>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div>
                        <label htmlFor="start_time" className="block font-medium text-ink mb-1">Giờ bắt đầu <span className="text-status-critical">*</span></label>
                        <input type="time" name="start_time" id="start_time" value={formData.start_time} onChange={handleFormInputChange}
                                className="w-full p-2.5 border border-border-strong rounded-lg focus:ring-2 focus:ring-brand-500"/>
                        {formErrors.start_time && <p className="text-status-critical-text text-xs mt-1">{formErrors.start_time}</p>}
                    </div>
                    <div>
                        <label htmlFor="duration_minutes" className="block font-medium text-ink mb-1">Thời lượng (phút) <span className="text-status-critical">*</span></label>
                        <input type="number" name="duration_minutes" id="duration_minutes" min="1" max="120" value={formData.duration_minutes} onChange={handleFormInputChange}
                            className="w-full p-2.5 border border-border-strong rounded-lg focus:ring-2 focus:ring-brand-500" placeholder="VD: 10" />
                        {formErrors.duration_minutes && <p className="text-status-critical-text text-xs mt-1">{formErrors.duration_minutes}</p>}
                    </div>
                </div>

                <div>
                  <label htmlFor="description" className="block font-medium text-ink mb-1">Mô tả</label>
                  <textarea name="description" id="description" value={formData.description} onChange={handleFormInputChange} rows="2"
                    className="w-full p-2.5 border border-border-strong rounded-lg focus:ring-2 focus:ring-brand-500" placeholder="Ghi chú thêm (nếu có)"></textarea>
                </div>

                 <div className="flex items-center pt-1">
                    <input type="checkbox" name="active" id="active" checked={formData.active} onChange={handleFormInputChange} className="h-4 w-4 text-brand-600 border-border-strong rounded focus:ring-brand-500 mr-2"/>
                    <label htmlFor="active" className="font-medium text-ink">Kích hoạt lịch trình này</label>
                 </div>

                <div className="flex gap-3 pt-2">
                    <button type="submit"
                        className="flex-1 bg-brand-600 hover:bg-brand-700 transition text-white font-medium py-2.5 rounded-lg disabled:opacity-70"
                        disabled={loading}
                    >
                        {isEditing ? "Cập nhật" : "Thêm mới"}
                    </button>
                    {isEditing && (
                        <button type="button" onClick={handleCancelEdit}
                            className="flex-1 bg-gray-200 hover:bg-gray-300 transition text-ink font-medium py-2.5 rounded-lg">
                            Hủy
                        </button>
                    )}
                </div>
              </form>
            </div>

            {/* Event List & History - Col 2 & 3 */}
            <div className="lg:col-span-2 space-y-6 min-w-0">
                 {/* Upcoming Events */}
                <div className="bg-surface shadow-sm border border-border rounded-2xl p-5 sm:p-6">
                <h2 className="text-lg sm:text-xl font-semibold text-ink mb-4 flex items-center gap-2">
                    <CalendarDays size={20} className="text-brand-600 shrink-0" aria-hidden="true"/>
                    <span>Danh sách lịch trình</span>
                     <button type="button" onClick={()=> fetchSchedules()} title="Làm mới danh sách lịch" aria-label="Làm mới danh sách lịch" className="ml-auto p-1.5 rounded-full hover:bg-surface-muted transition-colors disabled:opacity-50" disabled={loading}>
                        <RefreshCw size={16} className={`text-ink-subtle ${loading ? 'animate-spin': ''}`} aria-hidden="true"/>
                    </button>
                </h2>
                 {loading && events.length === 0 && <p className="text-ink-subtle text-sm">Đang tải danh sách...</p>}
                 {!loading && events.length === 0 && <p className="text-ink-subtle text-sm italic">Chưa có lịch trình nào được tạo.</p>}
                {events.length > 0 && (
                    <div className="max-h-[400px] overflow-auto">
                    <table className="w-full text-left text-sm">
                        <thead className="bg-surface-subtle sticky top-0">
                        <tr>
                            <th className="p-3 font-semibold text-ink-muted">Tên lịch</th>
                            <th className="p-3 font-semibold text-ink-muted">Ngày tưới</th>
                            <th className="p-3 font-semibold text-ink-muted">Giờ</th>
                            <th className="p-3 font-semibold text-ink-muted">Thời lượng</th>
                            <th className="p-3 font-semibold text-ink-muted">Trạng thái</th>
                            <th className="p-3 font-semibold text-ink-muted text-center">Thao tác</th>
                        </tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                        {events.map((event) => (
                            <tr key={event.id} className="hover:bg-brand-50/50 transition-colors">
                            <td className="p-3 font-medium text-ink">{event.name}</td>
                            <td className="p-3 text-ink-muted">
                                {event.days.map(d => daysOfWeekMap.find(m => m.value === d)?.label || d).join(', ')}
                            </td>
                            <td className="p-3 text-ink-muted whitespace-nowrap">{event.start_time}</td>
                            <td className="p-3 text-ink-muted whitespace-nowrap">{event.duration_seconds / 60} phút</td>
                            <td className="p-3">
                                <span className={`inline-block whitespace-nowrap px-2 py-0.5 text-xs rounded-full font-semibold ${event.active ? 'bg-status-ok-bg text-status-ok-text' : 'bg-status-critical-bg text-status-critical-text'}`}>
                                {event.active ? 'Hoạt động' : 'Tạm dừng'}
                                </span>
                            </td>
                            <td className="p-3 text-center whitespace-nowrap">
                                <button type="button" onClick={() => handleEditEvent(event)} title="Chỉnh sửa" aria-label={`Chỉnh sửa lịch ${event.name}`} className="p-1.5 hover:bg-amber-100 rounded-full text-amber-700 transition-colors"><Pencil className="w-4 h-4" aria-hidden="true" /></button>
                                <button type="button" onClick={() => handleDeleteEvent(event.id)} title="Xóa" aria-label={`Xóa lịch ${event.name}`} className="p-1.5 hover:bg-red-100 rounded-full text-status-critical-text transition-colors ml-1"><Trash2 className="w-4 h-4" aria-hidden="true" /></button>
                            </td>
                            </tr>
                        ))}
                        </tbody>
                    </table>
                    </div>
                )}
                </div>
                
                {/* History */}
                <div className="bg-surface shadow-sm border border-border rounded-2xl p-5 sm:p-6">
                <h2 className="text-lg sm:text-xl font-semibold text-ink mb-4 flex items-center gap-2">
                    <Clock size={20} className="text-status-ok shrink-0" aria-hidden="true"/>
                    <span>Lịch sử tưới</span>
                </h2>
                 {loading && history.length === 0 && <p className="text-ink-subtle text-sm">Đang tải lịch sử...</p>}
                 {!loading && history.length === 0 && <p className="text-ink-subtle text-sm italic">Chưa có dữ liệu lịch sử tưới.</p>}
                 {history.length > 0 && (
                    <div className="max-h-[300px] overflow-auto">
                    <table className="w-full text-left text-sm">
                        <thead className="bg-gray-50 sticky top-0">
                        <tr>
                            <th className="p-3 font-semibold text-gray-600">Sự kiện</th>
                            <th className="p-3 font-semibold text-gray-600">Ngày</th>
                            <th className="p-3 font-semibold text-gray-600">Thời gian</th>
                            <th className="p-3 font-semibold text-gray-600">Thời lượng</th>
                            <th className="p-3 font-semibold text-gray-600">Độ ẩm đất</th>
                            <th className="p-3 font-semibold text-gray-600">Trạng thái</th>
                        </tr>
                        </thead>
                         <tbody className="divide-y divide-gray-100">
                        {history.map((h, index) => (
                            <tr key={h.id || index} className="hover:bg-green-50/50 transition-colors">
                                <td className="p-3 font-medium text-gray-800">{h.title || `ID: ${h.id?.slice(-5)}`}</td>
                                <td className="p-3 text-gray-600">{h.date}</td>
                                <td className="p-3 text-gray-600">{h.time}</td>
                                <td className="p-3 text-gray-600">{h.duration_minutes ? `${h.duration_minutes} phút` : 'N/A'}</td>
                                <td className="p-3 text-gray-600">{h.moisture !== "N/A" ? `${h.moisture}%` : 'N/A'}</td>
                                <td className="p-3">
                                    <span className={`px-2 py-0.5 text-xs rounded-full font-semibold capitalize ${
                                        h.status === 'completed' || h.status === 'applied' ? 'bg-green-100 text-green-700' :
                                        h.status === 'failed' ? 'bg-red-100 text-red-600' : 'bg-gray-100 text-gray-700'}`}>
                                    {h.status || 'Không rõ'}
                                    </span>
                                </td>
                            </tr>
                        ))}
                        </tbody>
                    </table>
                    </div>
                 )}
                </div>
            </div>
          </div>
        </main>
        <Footer />
      </div>
    </div>
  );
};

const Schedule = () => (
  <ScheduleProvider>
    <ScheduleContent />
  </ScheduleProvider>
);

export default Schedule;