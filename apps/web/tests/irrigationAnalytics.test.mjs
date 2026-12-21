import test from "node:test";
import assert from "node:assert/strict";
import {
  analyticsParams,
  buildPrintModel,
  canViewIrrigationAnalytics,
  coverage,
  delta,
  duration,
  efficiency,
  exclusionLabel,
  formatDateTime,
  inspectionLabel,
  litres,
  mondayOf,
  percentChange,
  ratioPercent,
  runStateLabel,
  shiftDate,
  weekRangeLabel,
} from "../src/utils/irrigationAnalyticsFormat.js";

test("formats acceptance metrics, zero values, missing values, and ratios", () => {
  assert.equal(duration(360), "6 phút");
  assert.equal(duration(120), "2 phút");
  assert.equal(duration(null), "—");
  assert.equal(litres(48), "48 L");
  assert.equal(litres(0), "0 L");
  assert.equal(litres(null), "—");
  assert.equal(delta(4), "+4 điểm\u00A0%");
  assert.equal(delta(0), "0 điểm\u00A0%");
  assert.equal(delta(-3), "-3 điểm\u00A0%");
  assert.equal(coverage(0.8), "80%");
  assert.equal(coverage(null), "—");
  assert.equal(efficiency(0.125), "0,125 điểm\u00A0%/L");
  assert.equal(efficiency(null), "Chưa đủ dữ liệu");
  assert.equal(efficiency(null, "source_unavailable"), "Nguồn nhật ký lỗi");
  assert.equal(percentChange(null), "Không đủ đối chiếu");
  assert.equal(percentChange(25), "+25%");
  assert.equal(ratioPercent(3, 4), " (75%)");
  assert.equal(ratioPercent(null, 4), "");
});

test("snaps dates to Monday and formats week ranges across year boundaries", () => {
  assert.equal(mondayOf("2026-12-16"), "2026-12-14");
  assert.equal(mondayOf("2026-12-20"), "2026-12-14");
  assert.equal(mondayOf("2026-12-14"), "2026-12-14");
  assert.equal(mondayOf("2026-02-30"), "");
  assert.equal(shiftDate("2026-12-28", 7), "2027-01-04");
  assert.equal(weekRangeLabel({ week_start: "2026-12-14", week_end: "2026-12-21" }), "14/12–20/12/2026");
  assert.equal(weekRangeLabel({ week_start: "2026-12-28", week_end: "2027-01-04" }), "28/12/2026–03/01/2027");
  assert.match(formatDateTime("2026-12-14T01:00:00.000Z", "Asia/Ho_Chi_Minh"), /08:00:00/);
});

test("labels inspections, unconfirmed states, and exclusion reasons", () => {
  assert.equal(inspectionLabel("ineffective_watering"), "Tưới nhiều nhưng độ ẩm không tăng");
  assert.equal(inspectionLabel("pump_no_recorded_water"), "Bơm chạy nhưng chưa ghi nhận nước");
  assert.equal(runStateLabel({ waiting_post_moisture: true }), "Chờ số đo sau tưới");
  assert.equal(runStateLabel({ status: "running", confirmed: false }), "Đang chạy");
  assert.equal(runStateLabel({ status: "running_uncertain", confirmed: false }), "Đang chạy (chưa rõ mốc bật)");
  assert.equal(runStateLabel({ status: "unknown_duration", confirmed: false }), "Chưa xác định thời lượng");
  assert.equal(runStateLabel({ confirmed: true, sufficient_data: true }), "Đủ dữ liệu");
  assert.match(exclusionLabel("readings_unavailable"), /Cassandra/);
  assert.match(exclusionLabel("overlapping_irrigation"), /ảnh hưởng/);
});

test("print model and query params match active Web filters", () => {
  const filters = { week_start: "2026-12-14", gh: "gh01", zone: "z1" };
  assert.deepEqual(analyticsParams(filters), { week_start: "2026-12-14", gh: "gh01", zone: "z1" });
  assert.deepEqual(analyticsParams(filters, { limit: 20, cursor: "c1" }), {
    week_start: "2026-12-14",
    gh: "gh01",
    zone: "z1",
    limit: 20,
    cursor: "c1",
  });

  const report = {
    week_start: "2026-12-14",
    week_end: "2026-12-21",
    timezone: "Asia/Ho_Chi_Minh",
    generated_at: "2026-12-21T03:00:00.000Z",
    filters: { gh: "gh01", zone: "z1" },
    provisional: true,
    summary: { run_count: 3, pump_water_litres: 48, sensor_water_litres: 50 },
    comparison: { previous_week_start: "2026-12-07" },
    days: [{ day: "2026-12-14" }],
    zones: [{ greenhouse_id: "gh01", zone_id: "z1" }],
    ranking: [{ greenhouse_id: "gh01", rank: 1 }],
    runs: [{ run_id: "A" }, { run_id: "B" }, { run_id: "C" }],
    criteria: { min_ranking_runs: 3 },
    data_quality: { source_errors: {}, raw_detail_limited: false },
  };
  const model = buildPrintModel(report);
  assert.equal(model.week_start, report.week_start);
  assert.deepEqual(model.filters, report.filters);
  assert.equal(model.generated_at, report.generated_at);
  assert.equal(model.provisional, true);
  assert.equal(model.runs.length, 3);
  assert.deepEqual(model.comparison, report.comparison);
});

test("restricts irrigation analytics UI to admin and manager", () => {
  assert.equal(canViewIrrigationAnalytics((r) => r === "admin"), true);
  assert.equal(canViewIrrigationAnalytics((r) => r === "manager"), true);
  assert.equal(canViewIrrigationAnalytics((r) => r === "user"), false);
  assert.equal(canViewIrrigationAnalytics(null), false);
});
