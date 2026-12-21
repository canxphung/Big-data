import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import sensorService from '../utils/sensorService';
import { getCatalog, getZones } from '../utils/bigdataService';
import { SensorStatus } from '../utils/sensorTypes';
import { usePolling } from './usePolling';

const emptySensor = {
  value: null, unit: '', status: SensorStatus.UNKNOWN, timestamp: null, analysis: null,
};

export const useSensorData = (options = {}) => {
  const {
    autoRefresh = true, refreshInterval = 30000, gh: requestedGh, zone: requestedZone,
  } = options;
  const [selected, setSelected] = useState(null);
  const fetchTopology = useCallback(async (signal) => {
    const [catalog, zones] = await Promise.all([getCatalog(signal), getZones(signal)]);
    return { catalog, zones };
  }, []);
  const topology = usePolling(fetchTopology, 0);
  const greenhouses = useMemo(() => topology.data?.zones?.greenhouses || [], [topology.data]);

  useEffect(() => {
    if (requestedGh && requestedZone) {
      setSelected({ gh: requestedGh, zone: requestedZone });
      return;
    }
    const stillExists = greenhouses.some((greenhouse) => greenhouse.greenhouse_id === selected?.gh
      && greenhouse.zones.some((item) => item.zone_id === selected?.zone));
    if (!stillExists) {
      const greenhouse = greenhouses.find((item) => item.zones?.length);
      setSelected(greenhouse ? { gh: greenhouse.greenhouse_id, zone: greenhouse.zones[0].zone_id } : null);
    }
  }, [greenhouses, requestedGh, requestedZone, selected]);

  const gh = requestedGh || selected?.gh;
  const zone = requestedZone || selected?.zone;
  const fetchCurrent = useCallback((signal) => {
    if (!gh || !zone) return Promise.resolve(null);
    return sensorService.fetchCurrentSensorData(true, { gh, zone, signal });
  }, [gh, zone]);
  const current = usePolling(fetchCurrent, autoRefresh ? refreshInterval : 0, [gh, zone]);
  const data = current.data;
  const sensors = useMemo(() => data?.sensors || {}, [data]);
  const error = current.error?.message || topology.error?.message || null;
  const stale = Boolean(data?.is_stale || data?.stale
    || Object.values(sensors).some((sensor) => sensor.isStale));
  const lastEvent = data?.timestamp ? new Date(data.timestamp) : null;

  const selectZone = useCallback((nextGh, nextZone) => {
    setSelected(typeof nextGh === 'object' ? nextGh : { gh: nextGh, zone: nextZone });
  }, []);
  const rawError = current.error || topology.error;
  const refreshTopology = topology.refresh;
  const refreshCurrent = current.refresh;
  const refresh = useCallback(() => {
    refreshTopology();
    return refreshCurrent();
  }, [refreshTopology, refreshCurrent]);

  const getSensorInfo = useCallback((sensorType) => {
    const sensor = sensors[sensorType];
    if (!sensor) return emptySensor;
    return {
      ...sensor,
      isOnline: !sensor.isStale && sensor.status !== SensorStatus.ERROR,
      isNormal: sensor.status === SensorStatus.NORMAL,
      isWarning: sensor.status === SensorStatus.WARNING,
      isCritical: sensor.status === SensorStatus.CRITICAL,
    };
  }, [sensors]);

  const getProblematicSensors = useCallback(() => Object.entries(sensors)
    .filter(([, sensor]) => [SensorStatus.WARNING, SensorStatus.CRITICAL, SensorStatus.ERROR].includes(sensor.status))
    .map(([type, sensor]) => ({ type, ...sensor, recommendation: sensor.analysis?.recommendation || null })), [sensors]);

  const getOverallStatus = useCallback(() => data?.overall_status || SensorStatus.UNKNOWN, [data]);
  const hasWarnings = useCallback(() => getProblematicSensors().length > 0, [getProblematicSensors]);
  const analyzeSensor = useCallback(async (sensorType) => {
    try {
      const result = await sensorService.analyzeSensor(sensorType, true);
      return { success: true, ...result };
    } catch (analysisError) {
      return { success: false, error: analysisError.message };
    }
  }, []);

  return {
    data,
    sensors,
    catalog: topology.data?.catalog || null,
    zones: topology.data?.zones || null,
    greenhouses,
    selectedZone: gh && zone ? { gh, zone } : null,
    selectZone,
    loading: (current.loading || topology.loading) && !data,
    refreshing: current.loading || topology.loading,
    error,
    rawError,
    topologyError: topology.error?.message || null,
    refreshTopology,
    lastUpdated: lastEvent && !Number.isNaN(lastEvent.getTime()) ? lastEvent : null,
    lastFetch: current.lastUpdated,
    stale,
    empty: !greenhouses.length || Boolean(data?.empty),
    refresh,
    refreshData: refresh,
    analyzeSensor,
    getSensorInfo,
    getRecommendation: sensorService.getRecommendation,
    hasWarnings,
    getProblematicSensors,
    getOverallStatus,
    isLoading: current.loading,
    hasError: Boolean(error),
    isOnline: !error && Boolean(data) && !stale,
    connectionStatus: error ? 'error' : stale ? 'stale' : current.loading && !data ? 'connecting' : 'connected',
  };
};

export const useSensorHistory = (options = {}) => {
  const {
    hours = 24, sensorTypes = ['temperature', 'moisture', 'light', 'soil'],
    autoRefresh = false, refreshInterval = 300000, gh, zone,
  } = options;
  const sensorKey = sensorTypes.join(',');
  const fetchHistory = useCallback((signal) => {
    if (!gh || !zone) return Promise.resolve(null);
    return sensorService.fetchHistoricalData({
      hours, sensorTypes: sensorKey.split(','), gh, zone, signal, forceRefresh: true,
    });
  }, [hours, sensorKey, gh, zone]);
  const history = usePolling(fetchHistory, autoRefresh ? refreshInterval : 0, [hours, sensorKey, gh, zone]);

  return {
    chartData: history.data?.chartData || {},
    metadata: {
      timestamp: history.data?.timestamp,
      source: history.data?.source,
      period_hours: history.data?.period_hours,
    },
    loading: history.loading,
    error: history.error?.message || null,
    rawError: history.error,
    lastUpdated: history.data?.timestamp ? new Date(history.data.timestamp) : null,
    lastFetch: history.lastUpdated,
    stale: Boolean(history.data?.stale),
    empty: Boolean(history.data?.empty),
    refresh: history.refresh,
    fetchData: history.refresh,
    isLoading: history.loading,
    hasError: Boolean(history.error),
  };
};

/**
 * Tải từng chuỗi lịch sử cảm biến độc lập: lỗi một chuỗi (ví dụ 503 ở humidity) không làm mất các chuỗi còn lại,
 * mỗi chuỗi có trạng thái loading/error/retry riêng và tự hủy request cũ khi đổi zone/nhà kính/khoảng thời gian.
 */
export const useIndependentSeriesHistory = ({
  gh,
  zone,
  sensorTypes = [],
  hours = 24,
  enabled = true,
  revision = 0,
} = {}) => {
  const sensorKey = sensorTypes.join(',');
  const [state, setState] = useState({});
  const [windowEnd, setWindowEnd] = useState(null);
  const controllersRef = useRef({});
  const seqRef = useRef({});
  const windowRef = useRef(null);

  const loadOne = useCallback(async (type, targetWindow) => {
    if (!gh || !enabled || !type) return;
    controllersRef.current[type]?.abort();
    const controller = new AbortController();
    controllersRef.current[type] = controller;
    const reqId = (seqRef.current[type] || 0) + 1;
    seqRef.current[type] = reqId;

    setState((prev) => ({
      ...prev,
      [type]: { ...(prev[type] || {}), loading: true, error: null },
    }));

    try {
      const result = await sensorService.fetchSeriesHistory({
        gh,
        zone,
        sensorType: type,
        hours,
        from: targetWindow.from,
        to: targetWindow.to,
        signal: controller.signal,
      });
      if (controller.signal.aborted || seqRef.current[type] !== reqId) return;
      setState((prev) => ({
        ...prev,
        [type]: { data: result, error: null, loading: false, fetchedAt: new Date() },
      }));
    } catch (err) {
      if (controller.signal.aborted || seqRef.current[type] !== reqId) return;
      setState((prev) => ({
        ...prev,
        [type]: { ...(prev[type] || {}), data: prev[type]?.data || null, error: err, loading: false },
      }));
    }
  }, [gh, zone, hours, enabled]);

  useEffect(() => {
    const types = sensorKey ? sensorKey.split(',').filter(Boolean) : [];
    const controllers = controllersRef.current;
    const seqs = seqRef.current;
    Object.values(controllers).forEach((c) => c?.abort());
    controllersRef.current = {};

    if (!enabled || !gh || !types.length) {
      setState({});
      setWindowEnd(null);
      windowRef.current = null;
      return undefined;
    }

    const to = new Date();
    const from = new Date(to.getTime() - hours * 3600e3);
    windowRef.current = { from, to };
    setWindowEnd(to);

    const initial = {};
    for (const type of types) {
      initial[type] = { data: null, error: null, loading: true, fetchedAt: null };
    }
    setState(initial);

    types.forEach((type) => {
      loadOne(type, { from, to });
    });

    return () => {
      Object.values(controllersRef.current).forEach((c) => c?.abort());
      types.forEach((type) => {
        seqs[type] = (seqs[type] || 0) + 1;
      });
    };
  }, [gh, zone, sensorKey, hours, enabled, revision, loadOne]);

  const retrySensor = useCallback((type) => {
    const win = windowRef.current || (() => {
      const to = new Date();
      return { from: new Date(to.getTime() - hours * 3600e3), to };
    })();
    if (!windowRef.current) {
      windowRef.current = win;
      setWindowEnd(win.to);
    }
    return loadOne(type, win);
  }, [hours, loadOne]);

  const refreshAll = useCallback(() => {
    const types = sensorKey ? sensorKey.split(',').filter(Boolean) : [];
    if (!enabled || !gh || !types.length) return;
    const to = new Date();
    const from = new Date(to.getTime() - hours * 3600e3);
    windowRef.current = { from, to };
    setWindowEnd(to);
    types.forEach((type) => {
      loadOne(type, { from, to });
    });
  }, [gh, sensorKey, hours, enabled, loadOne]);

  return { series: state, windowEnd, retrySensor, refreshAll };
};

export const useSensorAnalysis = (sensorType) => {
  const [state, setState] = useState({ analysis: null, loading: false, error: null });
  const analyzeData = useCallback(async (collectFresh = false) => {
    if (!sensorType) return null;
    setState((previous) => ({ ...previous, loading: true, error: null }));
    try {
      const analysis = await sensorService.analyzeSensor(sensorType, collectFresh);
      setState({ analysis, loading: false, error: null });
      return analysis;
    } catch (error) {
      setState((previous) => ({ ...previous, loading: false, error: error.message }));
      return null;
    }
  }, [sensorType]);

  useEffect(() => {
    analyzeData(false);
  }, [analyzeData]);

  return {
    ...state,
    analyzeData,
    refresh: () => analyzeData(true),
    isLoading: state.loading,
    hasError: Boolean(state.error),
  };
};
