import { useState } from 'react';
import { FlaskConical } from 'lucide-react';
import Modal from '../../components/Modal';
import Button from '../../components/ui/Button';
import { Select } from '../../components/ui/Field';
import { usePolling } from '../../hooks/usePolling';
import { API_ENDPOINTS } from '../../utils/constants';
import api from '../../utils/api';
import { errorMessage } from '../../utils/bigdataService';
import { usable } from '../../utils/irrigation';

const endpoint = API_ENDPOINTS.CORE_OPERATIONS.SIMULATOR_FAULTS;
const scenarios = {
  spike: ['Số đo đột biến', 'Đưa mẫu kế tiếp ra ngoài khoảng hợp lệ.'],
  dropout: ['Mất tín hiệu cả zone', 'Tạm ngừng gửi số đo của tất cả cảm biến trong zone.'],
  stuck: ['Cảm biến đứng giá trị', 'Giữ nguyên số đo để kiểm tra luật phát hiện cảm biến bị kẹt.'],
};

function FaultForm({ gh, zone, sensors, readings, close }) {
  const { data, error, refresh } = usePolling(async signal => (await api.get(endpoint, { signal })).data, 0);
  const [fault, setFault] = useState('spike');
  const [type, setType] = useState('temperature');
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [failure, setFailure] = useState('');
  const point = readings?.[fault === 'dropout' ? 'temperature' : type];
  const types = (data?.sensor_types || []).filter(id => sensors[id]);
  const eligible = usable(point) && point.source === 'simulator' && (fault === 'dropout' || types.includes(type));
  const config = data?.scenarios?.[fault];

  async function submit() {
    setSending(true);
    setFailure('');
    try {
      await api.post(endpoint + '/' + gh + '/' + zone, fault === 'dropout' ? { fault } : { fault, sensor_type: type });
      setSent(true);
    } catch (err) {
      setFailure(errorMessage(err));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="space-y-4 text-sm">
      <p className="font-semibold">{gh} / {zone}</p>
      <label className="block">Kịch bản
        <Select value={fault} disabled={sending || sent} onChange={e => { setFault(e.target.value); setFailure(''); }}>
          {Object.entries(scenarios).map(([id, [label]]) => <option key={id} value={id}>{label}</option>)}
        </Select>
      </label>
      {fault !== 'dropout' && <label className="block">Cảm biến
        <Select value={type} disabled={sending || sent} onChange={e => { setType(e.target.value); setFailure(''); }}>
          {types.map(id => <option key={id} value={id}>{sensors[id].label}</option>)}
        </Select>
      </label>}
      <p className="leading-6 text-ink-muted">{scenarios[fault][1]} {config?.duration_s && 'Thời lượng ' + config.duration_s + ' giây.'} Sự cố sẽ đi vào dữ liệu và cảnh báo của pipeline.</p>
      {sent ? <p role="status" className="text-brand-700">MQTT đã nhận lệnh. Theo dõi số đo và cảnh báo của zone để xác minh kết quả.</p>
        : error ? <p role="alert">{errorMessage(error)} <button className="underline" onClick={refresh}>Thử lại</button></p>
          : !data ? <p>Đang kiểm tra cấu hình…</p>
            : !data.enabled ? <p className="text-status-warning-text">Đang tắt. Khi chạy demo, bật SIM_FAULT_UI và SIM_FAULT_COMMANDS trên stack mô phỏng.</p>
              : !eligible && <p className="text-status-warning-text">Cần số đo mới từ simulator {fault === 'dropout' && '(nhiệt độ)'}.</p>}
      {failure && <p role="alert" className="text-status-critical-text">{failure}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="secondary" onClick={close}>Đóng</Button>
        {!sent && <Button variant="danger" disabled={!eligible || !data?.enabled || !config || sending} onClick={submit}>
          {sending ? 'Đang gửi…' : 'Xác nhận mô phỏng'}
        </Button>}
      </div>
    </div>
  );
}

export default function FaultDialog(props) {
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  return <>
    <Button variant="secondary" onClick={() => setOpen(true)}><FlaskConical size={15} />Mô phỏng sự cố</Button>
    <Modal isOpen={open} onClose={close} title="Mô phỏng sự cố cảm biến">
      <FaultForm {...props} close={close} />
    </Modal>
  </>;
}
