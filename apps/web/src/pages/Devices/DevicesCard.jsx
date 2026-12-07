import React, { useState } from 'react';
import { sensorStatusPresentation } from '../../utils/sensorPresentation';
import './FlipCard.css';

const DevicesCard = ({
  title, value, sub, detail, feedId, date, time, status = 'unknown', analysis = null,
  metadata = null, recommendations = [], stale = false,
}) => {
  const [flipped, setFlipped] = useState(false);
  const style = sensorStatusPresentation(stale ? 'unknown' : status);
  const StatusIcon = style.icon;
  const details = [
    analysis?.description ? ['Đánh giá', analysis.description] : null,
    typeof analysis?.needs_water === 'boolean' ? ['Cần tưới', analysis.needs_water ? 'Có' : 'Không'] : null,
    analysis?.risk_level ? ['Rủi ro', analysis.risk_level] : null,
  ].filter(Boolean);

  return (
    <button
      type="button"
      className="perspective h-full w-full text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-2 rounded-lg"
      onClick={() => setFlipped((current) => !current)}
      aria-expanded={flipped}
      aria-label={`${title}: ${value ?? 'chưa có dữ liệu'} ${sub || ''}. ${flipped ? 'Ẩn' : 'Xem'} chi tiết`}
    >
      <div className={`relative w-full h-full transition-transform duration-500 transform-style-preserve-3d ${flipped ? 'rotate-y-180' : ''}`}>
        <div className={`absolute inset-0 bg-surface rounded-lg p-4 sm:p-5 shadow-lg border-2 ${style.bg} ${style.border} backface-hidden flex flex-col`}>
          <div className="flex justify-between items-start gap-2">
            <h2 className="text-base font-semibold text-ink">{title}</h2>
            <StatusIcon size={22} className={`shrink-0 ${style.text}`} aria-hidden="true" />
          </div>
          <div className="flex flex-1 flex-col items-center justify-center py-4 text-center">
            <div className="text-2xl font-bold text-ink break-all">{value ?? '—'}</div>
            <p className="text-sm text-ink-subtle mt-1">{sub}</p>
          </div>
          <div className="text-center">
            <p className={`text-sm font-medium ${style.text}`}>
              {stale ? 'Dữ liệu đã cũ' : style.label}
            </p>
            <p className="text-xs text-ink-subtle mt-1">{time && time !== '—' ? `Đo lúc ${time}` : 'Chưa có thời điểm đo'}</p>
          </div>
        </div>

        <div className="absolute inset-0 bg-surface rounded-lg p-4 shadow-lg transform rotate-y-180 backface-hidden overflow-y-auto text-xs sm:text-sm border-2 border-border">
          <h2 className="text-base font-bold mb-2 text-ink">Chi tiết: {title}</h2>
          <p className="text-ink-muted mb-3">{detail}</p>
          <dl className="space-y-1.5 mb-3">
            <div className="flex justify-between gap-2"><dt className="text-ink-subtle">Ngày</dt><dd className="text-ink">{date || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-ink-subtle">Giờ</dt><dd className="text-ink">{time || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-ink-subtle">Thiết bị</dt><dd className="text-ink font-mono text-xs break-all">{feedId || '—'}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-ink-subtle">Giá trị</dt><dd className="text-ink font-bold">{value ?? '—'} {sub}</dd></div>
            <div className="flex justify-between gap-2"><dt className="text-ink-subtle">Trạng thái backend</dt><dd className={`font-semibold ${style.text}`}>{status}</dd></div>
          </dl>
          {details.length > 0 && (
            <dl className="mb-3 pt-2 border-t border-border space-y-1">
              {details.map(([label, detailValue]) => (
                <div key={label} className="flex justify-between gap-2"><dt className="text-ink-muted">{label}</dt><dd className="text-right text-ink">{detailValue}</dd></div>
              ))}
            </dl>
          )}
          {recommendations.length > 0 && (
            <div className="mb-3 pt-2 border-t border-border">
              <h3 className="font-semibold text-ink mb-1">Khuyến nghị từ backend</h3>
              <p className="p-2 bg-brand-50 rounded text-brand-800">{recommendations[0].action || recommendations[0].message}</p>
            </div>
          )}
          {metadata && (
            <dl className="pt-2 border-t border-border text-ink-subtle">
              {Object.entries(metadata).map(([key, metadataValue]) => (
                <div key={key} className="flex justify-between gap-2 text-xs"><dt>{key.replace(/_/g, ' ')}</dt><dd>{String(metadataValue)}</dd></div>
              ))}
            </dl>
          )}
          <p className="mt-3 text-center text-xs text-ink-subtle">Nhấn Enter hoặc Space để lật lại</p>
        </div>
      </div>
    </button>
  );
};

export default DevicesCard;
