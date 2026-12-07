import React, { useState } from 'react';
import { AlertTriangle, CheckCircle, Clock } from 'lucide-react';
import './FlipCard.css';

const STATUS = {
  normal: { color: '#10b981', bg: 'bg-emerald-50', border: 'border-emerald-200', icon: CheckCircle, label: 'Bình thường' },
  optimal: { color: '#10b981', bg: 'bg-emerald-50', border: 'border-emerald-200', icon: CheckCircle, label: 'Bình thường' },
  warning: { color: '#d97706', bg: 'bg-amber-50', border: 'border-amber-200', icon: AlertTriangle, label: 'Cảnh báo' },
  critical: { color: '#dc2626', bg: 'bg-red-50', border: 'border-red-200', icon: AlertTriangle, label: 'Nguy hiểm' },
  unknown: { color: '#6b7280', bg: 'bg-gray-50', border: 'border-gray-200', icon: Clock, label: 'Chưa có dữ liệu' },
};

const DevicesCard = ({
  title, value, sub, detail, feedId, date, time, status = 'unknown', analysis = null,
  metadata = null, recommendations = [], stale = false,
}) => {
  const [flipped, setFlipped] = useState(false);
  const style = STATUS[status] || STATUS.unknown;
  const StatusIcon = style.icon;
  const details = [
    analysis?.description ? ['Đánh giá', analysis.description] : null,
    typeof analysis?.needs_water === 'boolean' ? ['Cần tưới', analysis.needs_water ? 'Có' : 'Không'] : null,
    analysis?.risk_level ? ['Rủi ro', analysis.risk_level] : null,
  ].filter(Boolean);

  return (
    <button
      type="button"
      className="perspective h-full w-full text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2 rounded-lg"
      onClick={() => setFlipped((current) => !current)}
      aria-expanded={flipped}
      aria-label={`${title}: ${value ?? 'chưa có dữ liệu'} ${sub || ''}. ${flipped ? 'Ẩn' : 'Xem'} chi tiết`}
    >
      <div className={`relative w-full h-full transition-transform duration-500 transform-style-preserve-3d ${flipped ? 'rotate-y-180' : ''}`}>
        <div className={`absolute inset-0 bg-white rounded-lg p-4 sm:p-5 shadow-lg border-2 ${style.bg} ${style.border} backface-hidden flex flex-col`}>
          <div className="flex justify-between items-start gap-2">
            <h2 className="text-base font-semibold text-gray-800">{title}</h2>
            <StatusIcon size={22} style={{ color: style.color }} aria-hidden="true" />
          </div>
          <div className="flex flex-1 flex-col items-center justify-center py-4 text-center">
            <div className="text-2xl font-bold text-gray-800 break-all">{value ?? '—'}</div>
            <p className="text-sm text-gray-500 mt-1">{sub}</p>
          </div>
          <div className="text-center">
            <p className="text-sm font-medium" style={{ color: style.color }}>
              {stale ? 'Dữ liệu đã cũ' : style.label}
            </p>
            <p className="text-xs text-gray-500 mt-1">{time && time !== '—' ? `Đo lúc ${time}` : 'Chưa có thời điểm đo'}</p>
          </div>
        </div>

        <div className="absolute inset-0 bg-white rounded-lg p-4 shadow-lg transform rotate-y-180 backface-hidden overflow-y-auto text-xs sm:text-sm border-2 border-gray-200">
          <h2 className="text-base font-bold mb-2 text-gray-800">Chi tiết: {title}</h2>
          <p className="text-gray-600 mb-3">{detail}</p>
          <dl className="space-y-1.5 mb-3">
            <div className="flex justify-between gap-2"><dt className="text-gray-500">Ngày</dt><dd className="text-gray-700">{date || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-gray-500">Giờ</dt><dd className="text-gray-700">{time || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-gray-500">Thiết bị</dt><dd className="text-gray-700 font-mono text-xs break-all">{feedId || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-gray-500">Giá trị</dt><dd className="text-gray-700 font-bold">{value ?? '—'} {sub}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-gray-500">Trạng thái backend</dt><dd className="font-semibold" style={{ color: style.color }}>{status}</dd></div>
          </dl>
          {details.length > 0 && (
            <dl className="mb-3 pt-2 border-t space-y-1">
              {details.map(([label, detailValue]) => (
                <div key={label} className="flex justify-between gap-2"><dt className="text-gray-600">{label}</dt><dd className="text-right text-gray-800">{detailValue}</dd></div>
              ))}
            </dl>
          )}
          {recommendations.length > 0 && (
            <div className="mb-3 pt-2 border-t">
              <h3 className="font-semibold text-gray-700 mb-1">Khuyến nghị từ backend</h3>
              <p className="p-2 bg-blue-50 rounded text-blue-800">{recommendations[0].action || recommendations[0].message}</p>
            </div>
          )}
          {metadata && (
            <dl className="pt-2 border-t text-gray-500">
              {Object.entries(metadata).map(([key, metadataValue]) => (
                <div key={key} className="flex justify-between gap-2 text-xs"><dt>{key.replace(/_/g, ' ')}</dt><dd>{String(metadataValue)}</dd></div>
              ))}
            </dl>
          )}
          <p className="mt-3 text-center text-xs text-gray-400">Nhấn Enter hoặc Space để lật lại</p>
        </div>
      </div>
    </button>
  );
};

export default DevicesCard;
