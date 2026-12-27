import {
  CalendarDays,
  CalendarPlus,
  CircleAlert,
  CircleCheck,
  Clock3,
  DoorOpen,
  Hourglass,
  MapPin,
  MessageSquareText,
  Phone,
  Wrench,
} from 'lucide-react';
import {
  LANGUAGE_LABELS,
  SLOT_LABELS,
  applianceLabel,
  scheduleStatusLabel,
  visitStatusLabel,
} from '../format.js';
import AnimatedNumber from './AnimatedNumber.jsx';

const SUMMARY_TILES = [
  { key: 'capacity', label: 'slots', Icon: CalendarDays, tone: 'teal' },
  { key: 'booked', label: 'booked', Icon: CircleCheck, tone: 'green' },
  { key: 'held', label: 'held', Icon: Hourglass, tone: 'amber' },
  { key: 'open', label: 'open', Icon: DoorOpen, tone: 'slate' },
];

function technicianInitials(name) {
  const parts = String(name || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (parts.length === 0) return '?';
  return parts
    .slice(0, 2)
    .map((part) => part[0])
    .join('')
    .toUpperCase();
}

function SlotCard({ slot, technicianName, index }) {
  const status = scheduleStatusLabel(slot.schedule_status);
  const statusClass = slot.schedule_status || 'open';
  const visitStatus = slot.visit_status ? visitStatusLabel(slot.visit_status) : null;
  const visitTone = slot.visit_status || '';
  const time = SLOT_LABELS[slot.slot_code] || slot.slot_code;
  const delay = `${Math.min(index, 8) * 45}ms`;

  if (!slot.visit_id) {
    return (
      <article
        className="slot-card slot-open"
        style={{ '--delay': delay }}
        aria-label={`${technicianName}, ${time}: Open`}
      >
        <div className="slot-top">
          <span className="slot-time">
            <Clock3 size={13} strokeWidth={2} aria-hidden="true" />
            {time}
          </span>
          <span className="badge badge-open">
            <span className="badge-dot" aria-hidden="true" />
            Open
          </span>
        </div>
        <div className="slot-open-body">
          <span className="slot-open-icon" aria-hidden="true">
            <CalendarPlus size={17} strokeWidth={1.8} />
          </span>
          <p className="slot-empty">Available to book</p>
        </div>
      </article>
    );
  }

  return (
    <article
      className={`slot-card slot-${statusClass}`}
      style={{ '--delay': delay }}
      aria-label={`${technicianName}, ${time}: ${status} for ${slot.customer_name || 'visit ' + slot.visit_id}`}
    >
      <div className="slot-top">
        <span className="slot-time">
          <Clock3 size={13} strokeWidth={2} aria-hidden="true" />
          {time}
        </span>
        <span className={`badge badge-${statusClass}`}>
          <span className="badge-dot" aria-hidden="true" />
          {status}
        </span>
      </div>
      <div className="slot-customer">
        <span className="slot-name">{slot.customer_name || `Visit #${slot.visit_id}`}</span>
        {slot.visit_id != null && <span className="slot-visit">Visit #{slot.visit_id}</span>}
      </div>
      <p className="slot-appliance">
        <Wrench size={12} strokeWidth={1.9} aria-hidden="true" />
        <span>
          {applianceLabel(slot.appliance)}
          {slot.language ? ` · ${LANGUAGE_LABELS[slot.language] || slot.language}` : ''}
        </span>
      </p>
      {slot.phone && (
        <p className="slot-detail">
          <Phone size={12} strokeWidth={1.9} aria-hidden="true" />
          <span>{slot.phone}</span>
        </p>
      )}
      {slot.problem && (
        <p className="slot-detail">
          <MessageSquareText size={12} strokeWidth={1.9} aria-hidden="true" />
          <span>Problem: {slot.problem}</span>
        </p>
      )}
      {slot.landmark && (
        <p className="slot-detail">
          <MapPin size={12} strokeWidth={1.9} aria-hidden="true" />
          <span>Landmark: {slot.landmark}</span>
        </p>
      )}
      <div className="slot-badges">
        {visitStatus && (
          <span className={`badge badge-visit-${visitTone}`}>{visitStatus}</span>
        )}
      </div>
    </article>
  );
}

function ScheduleSkeleton() {
  return (
    <div className="schedule-skeleton" role="status" aria-live="polite">
      <span className="sr-only">Loading the schedule…</span>
      <div className="schedule-head">
        <div className="skeleton-stack">
          <span className="sk sk-line sk-w-80" />
          <span className="sk sk-line sk-title sk-w-160" />
        </div>
        <div className="summary-grid">
          {[0, 1, 2, 3].map((item) => (
            <span className="sk sk-tile" key={item} />
          ))}
        </div>
      </div>
      {[0, 1].map((block) => (
        <div className="tech-skeleton" key={block}>
          <div className="tech-skeleton-head">
            <span className="sk sk-avatar" />
            <span className="sk sk-line sk-w-120" />
          </div>
          <div className="slot-grid">
            {[0, 1, 2, 3].map((item) => (
              <span className="sk sk-slot" key={item} />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

export default function ScheduleGrid({ schedule, status, error, onRetry }) {
  if (status === 'loading' && !schedule) {
    return <ScheduleSkeleton />;
  }

  if (status === 'error' && !schedule) {
    return (
      <div className="inline-error" role="alert">
        <span className="inline-error-icon" aria-hidden="true">
          <CircleAlert size={20} strokeWidth={1.9} />
        </span>
        <div className="inline-error-copy">
          <h3>Schedule could not load</h3>
          <p>{error?.message || 'The schedule request failed.'}</p>
        </div>
        <button type="button" className="btn btn-secondary btn-small" onClick={onRetry}>
          Retry schedule
        </button>
      </div>
    );
  }

  if (!schedule) {
    return (
      <div className="empty-state tab-empty">
        <span className="empty-icon-badge" aria-hidden="true">
          <CalendarDays size={22} strokeWidth={1.7} />
        </span>
        <h3>No schedule yet</h3>
        <p>
          Start the day run to see tomorrow&apos;s capacity, held reservations and bookings
          grouped by technician.
        </p>
      </div>
    );
  }

  const summary = schedule.summary || { capacity: 0, booked: 0, held: 0, open: 0 };
  const technicians = schedule.technicians || [];

  return (
    <div className="schedule-view">
      <div className="schedule-head">
        <div>
          <p className="eyebrow">
            <CalendarDays size={13} strokeWidth={2.2} aria-hidden="true" />
            Schedule for
          </p>
          <h3>{schedule.date}</h3>
        </div>
      </div>

      <div className="summary-grid" aria-label="Schedule summary">
        {SUMMARY_TILES.map(({ key, label, Icon, tone }) => (
          <div className={`summary-tile summary-tile-${tone}`} key={key}>
            <span className="summary-icon" aria-hidden="true">
              <Icon size={16} strokeWidth={2} />
            </span>
            <span className="summary-copy">
              <AnimatedNumber className="summary-value" value={summary[key]} />
              <span className="summary-label">{label}</span>
            </span>
          </div>
        ))}
      </div>

      <div className="legend" aria-label="Schedule legend">
        <span className="legend-item">
          <span className="badge badge-booked">
            <span className="badge-dot" aria-hidden="true" />
            Booked
          </span>
          confirmed by the customer
        </span>
        <span className="legend-item">
          <span className="badge badge-held">
            <span className="badge-dot" aria-hidden="true" />
            Held
          </span>
          reserved, awaiting a decision
        </span>
        <span className="legend-item">
          <span className="badge badge-open">
            <span className="badge-dot" aria-hidden="true" />
            Open
          </span>
          free slot
        </span>
      </div>

      {status === 'error' && (
        <div className="inline-error inline-error-soft" role="alert">
          <span className="inline-error-icon" aria-hidden="true">
            <CircleAlert size={18} strokeWidth={1.9} />
          </span>
          <p>Showing the last loaded schedule. Refresh failed: {error?.message}</p>
          <button type="button" className="btn btn-secondary btn-small" onClick={onRetry}>
            Retry schedule
          </button>
        </div>
      )}

      {technicians.length === 0 ? (
        <div className="empty-state tab-empty">
          <span className="empty-icon-badge" aria-hidden="true">
            <CalendarDays size={22} strokeWidth={1.7} />
          </span>
          <h3>No capacity on this date</h3>
          <p>There are no technician slots for {schedule.date}.</p>
        </div>
      ) : (
        <div className="technician-list">
          {technicians.map((tech) => (
            <section
              className="technician-block"
              key={tech.technician_id}
              aria-labelledby={`tech-${tech.technician_id}`}
            >
              <header className="technician-head">
                <div className="technician-id">
                  <span className="tech-avatar" aria-hidden="true">
                    {technicianInitials(tech.technician_name)}
                  </span>
                  <h4 id={`tech-${tech.technician_id}`}>{tech.technician_name}</h4>
                </div>
                <div className="technician-meta">
                  <div className="tech-load" aria-hidden="true">
                    {tech.slots.map((slot) => (
                      <span
                        key={slot.slot_code}
                        className={`tech-load-seg seg-${slot.schedule_status || 'open'}`}
                      />
                    ))}
                  </div>
                  <span className="technician-count">{tech.slots.length} slots</span>
                </div>
              </header>
              <div className="slot-grid">
                {tech.slots.map((slot, index) => (
                  <SlotCard
                    key={`${tech.technician_id}-${slot.slot_code}`}
                    slot={slot}
                    technicianName={tech.technician_name}
                    index={index}
                  />
                ))}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
