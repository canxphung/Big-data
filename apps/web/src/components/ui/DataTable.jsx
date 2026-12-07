import React from "react";

/**
 * Bảng dữ liệu có vùng cuộn ngang riêng trên mobile, không làm tràn toàn trang.
 */
const DataTable = ({ columns = [], rows = [], rowKey = (r, i) => r.id ?? i, emptyMessage = "Không có dữ liệu.", maxHeightClass = "" }) => {
  if (!rows.length) {
    return <p className="px-4 py-6 text-center text-sm text-ink-subtle">{emptyMessage}</p>;
  }

  return (
    <div className={`overflow-x-auto ${maxHeightClass}`}>
      <table className="min-w-full text-left text-sm">
        <thead className="sticky top-0 bg-surface-muted text-xs text-ink-muted">
          <tr>
            {columns.map((col) => (
              <th
                key={col.key}
                className={`whitespace-nowrap px-4 py-2.5 font-semibold ${col.align === "right" ? "text-right" : ""}`}
              >
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map((row, idx) => (
            <tr key={rowKey(row, idx)} className="hover:bg-surface-subtle">
              {columns.map((col) => (
                <td
                  key={col.key}
                  className={`whitespace-nowrap px-4 py-2.5 ${col.align === "right" ? "text-right tabular-nums" : ""} ${col.cellClassName || ""}`}
                >
                  {col.render ? col.render(row, idx) : row[col.key]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export default DataTable;
