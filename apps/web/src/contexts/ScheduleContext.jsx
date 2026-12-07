// contexts/ScheduleContext.jsx
import React, { useState, useEffect, useCallback, useMemo } from "react";
import schedulingService from "../utils/schedulingService";
import { ScheduleContext } from "./scheduleContextStore";

export const ScheduleProvider = ({ children }) => {
  const [events, setEvents] = useState([]);
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const fetchSchedulesAndExecutionHistory = useCallback(async () => {
    setLoading(true);
    setError(null);

    try {
      const schedulesRes = await schedulingService.getSchedules();
      if (schedulesRes.success) {
        const parsedEvents = (schedulesRes.data || []).map((item) => ({
          _id: item.id,
          id: item.id,
          title: item.name,
          name: item.name,
          days: item.days || [],
          start_time: item.start_time,
          duration_seconds: item.duration,
          active: item.active,
          description: item.description,
          created_at: item.created_at,
          updated_at: item.updated_at,
        })).sort((a, b) => {
          if (a.start_time && b.start_time) return a.start_time.localeCompare(b.start_time);
          return 0;
        });
        setEvents(parsedEvents);
      } else {
        setError((prev) => `${prev || ""} Lỗi tải lịch: ${schedulesRes.error}. `);
      }

      const historyRes = await schedulingService.getIrrigationHistory({ days: 30 });
      if (historyRes.success) {
        setHistory(historyRes.data);
        if (historyRes.message) console.info(historyRes.message);
      } else {
        setError((prev) => `${prev || ""} Lỗi tải lịch sử tưới: ${historyRes.error}. `);
      }
    } catch (err) {
      console.error("Error in fetchSchedulesAndExecutionHistory (context):", err);
      setError("Lỗi hệ thống khi tải dữ liệu lịch trình.");
      setEvents([]);
      setHistory([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchSchedulesAndExecutionHistory();
  }, [fetchSchedulesAndExecutionHistory]);

  const addSchedule = useCallback(async (scheduleDataFromForm) => {
    const payload = {
      name: scheduleDataFromForm.title,
      days: scheduleDataFromForm.days_of_week || [],
      start_time: scheduleDataFromForm.start_time,
      duration: parseInt(scheduleDataFromForm.duration_seconds || 0),
      active: typeof scheduleDataFromForm.active === "boolean" ? scheduleDataFromForm.active : true,
      description: scheduleDataFromForm.description || "",
    };

    const result = await schedulingService.createSchedule(payload);
    if (result.success) {
      fetchSchedulesAndExecutionHistory();
      return { success: true, message: result.message || "Lịch trình đã được thêm.", schedule: result.data };
    }
    return { success: false, message: result.error || "Không thể thêm lịch trình." };
  }, [fetchSchedulesAndExecutionHistory]);

  const deleteSchedule = useCallback(async (scheduleId) => {
    const result = await schedulingService.deleteSchedule(scheduleId);
    if (result.success) {
      fetchSchedulesAndExecutionHistory();
      return { success: true, message: result.message || "Lịch trình đã được xóa." };
    }
    return { success: false, message: result.error || "Không thể xóa lịch trình." };
  }, [fetchSchedulesAndExecutionHistory]);

  const updateSchedule = useCallback(async (scheduleId, scheduleDataFromForm) => {
    const payload = {
      name: scheduleDataFromForm.title,
      days: scheduleDataFromForm.days_of_week || [],
      start_time: scheduleDataFromForm.start_time,
      duration: parseInt(scheduleDataFromForm.duration_seconds || 0),
      active: typeof scheduleDataFromForm.active === "boolean" ? scheduleDataFromForm.active : true,
      description: scheduleDataFromForm.description || "",
    };
    const result = await schedulingService.updateSchedule(scheduleId, payload);
    if (result.success) {
      fetchSchedulesAndExecutionHistory();
      return { success: true, message: result.message || "Lịch trình đã được cập nhật.", schedule: result.data };
    }
    return { success: false, message: result.error || "Không thể cập nhật lịch trình." };
  }, [fetchSchedulesAndExecutionHistory]);

  const value = useMemo(() => ({
    events,
    history,
    loading,
    error,
    fetchSchedules: fetchSchedulesAndExecutionHistory,
    addSchedule,
    deleteSchedule,
    updateSchedule,
  }), [events, history, loading, error, fetchSchedulesAndExecutionHistory, addSchedule, deleteSchedule, updateSchedule]);

  return (
    <ScheduleContext.Provider value={value}>
      {children}
    </ScheduleContext.Provider>
  );
};
