import { CircleAlert, CircleCheck, ClipboardList, PhoneCall } from 'lucide-react';
import { RUN_STATUS_LABELS } from '../format.js';

const TONE_ICONS = {
  active: PhoneCall,
  review: ClipboardList,
  done: CircleCheck,
  failed: CircleAlert,
};

export default function StatusLabel({ status, children }) {
  const tone =
    status === 'completed'
      ? 'done'
      : status === 'awaiting_review'
        ? 'review'
        : status === 'failed'
          ? 'failed'
          : 'active';
  const label = children || RUN_STATUS_LABELS[status] || status;
  const Icon = TONE_ICONS[tone];

  return (
    <span className={`status-label status-${tone}`}>
      <Icon className="status-icon" size={13} strokeWidth={2.2} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}
