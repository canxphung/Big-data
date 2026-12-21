import { dailyCsv } from './analytics';

export function saveCsvBlob(content, filename) {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function saveDailyCsv(data, label) {
  const filename = [
    data.greenhouse_id,
    data.zone_id || 'all',
    data.sensor_type,
    data.from_day,
    data.to_day,
  ].join('_') + '.csv';
  saveCsvBlob(dailyCsv(data, label), filename);
}
