// contexts/ScheduleContext.jsx
// Danh sách lịch tưới (mỗi lịch một zone) và các thao tác thêm/sửa/xóa. Lịch sử tưới do IrrigationHistoryPanel tự tải.
import React, { useState, useEffect, useCallback, useMemo } from "react";
import schedulingService from "../utils/schedulingService";
import { ScheduleContext } from "./scheduleContextStore";

const toPayload = (form) => ({
  name: form.title,
  greenhouse_id: form.greenhouse_id,
  zone_id: form.zone_id,
  days: form.days_of_week || [],
  start_time: form.start_time,
  duration: parseInt(form.duration_seconds || 0, 10),
  active: typeof form.active === "boolean" ? form.active : true,
  description: form.description || "",
});

export const ScheduleProvider = ({ children }) => {
  const [events, setEvents] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const fetchSchedules = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const schedulesRes = await schedulingService.getSchedules(true);
      if (schedulesRes.success) {
        const parsedEvents = (schedulesRes.data || []).map((item) => ({
          id: item.id,
          name: item.name,
          greenhouse_id: item.greenhouse_id,
          zone_id: item.zone_id,
          days: item.days || [],
          start_time: item.start_time,
          duration_seconds: item.duration,
          active: item.active,
          description: item.description,
          created_at: item.created_at,
          updated_at: item.updated_at,
        })).sort((a, b) => (a.start_time || "").localeCompare(b.start_time || ""));
        setEvents(parsedEvents);
      } else {
        setError(`Lỗi tải lịch: ${schedulesRes.error}`);
      }
    } catch (err) {
      console.error("Error in fetchSchedules (context):", err);
      setError("Lỗi hệ thống khi tải danh sách lịch tưới.");
      setEvents([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchSchedules();
  }, [fetchSchedules]);

  const addSchedule = useCallback(async (form) => {
    const result = await schedulingService.createSchedule(toPayload(form));
    if (result.success) {
      fetchSchedules();
      return { success: true, message: result.message || "Lịch trình đã được thêm.", schedule: result.data };
    }
    return { success: false, message: result.error || "Không thể thêm lịch trình." };
  }, [fetchSchedules]);

  const deleteSchedule = useCallback(async (scheduleId) => {
    const result = await schedulingService.deleteSchedule(scheduleId);
    if (result.success) {
      fetchSchedules();
      return { success: true, message: result.message || "Lịch trình đã được xóa." };
    }
    return { success: false, message: result.error || "Không thể xóa lịch trình." };
  }, [fetchSchedules]);

  const updateSchedule = useCallback(async (scheduleId, form) => {
    const result = await schedulingService.updateSchedule(scheduleId, toPayload(form));
    if (result.success) {
      fetchSchedules();
      return { success: true, message: result.message || "Lịch trình đã được cập nhật.", schedule: result.data };
    }
    return { success: false, message: result.error || "Không thể cập nhật lịch trình." };
  }, [fetchSchedules]);

  const value = useMemo(() => ({
    events,
    loading,
    error,
    fetchSchedules,
    addSchedule,
    deleteSchedule,
    updateSchedule,
  }), [events, loading, error, fetchSchedules, addSchedule, deleteSchedule, updateSchedule]);

  return (
    <ScheduleContext.Provider value={value}>
      {children}
    </ScheduleContext.Provider>
  );
};
