import {
  BadgeCheck,
  Ban,
  Bot,
  CalendarCheck,
  CircleCheck,
  CircleDot,
  ClipboardList,
  Clock3,
  Hand,
  Hash,
  Headset,
  Hourglass,
  LoaderCircle,
  Phone,
  Quote,
  Siren,
  TriangleAlert,
} from 'lucide-react';
import {
  SLOT_LABELS,
  SLOT_ORDER,
  formatTime,
  humanizeCode,
  scheduleStatusLabel,
} from '../format.js';

const EMPTY_DRAFT = {
  action: 'keep_held',
  technician_id: '',
  slot: '',
  note: '',
};

const RESOLUTION_LABELS = {
  keep_held: 'Kept held',
  assign: 'Assigned & booked',
  cancel: 'Cancelled',
  reviewed: 'Reviewed',
};

const ACTION_ICONS = {
  assign: CalendarCheck,
  keep_held: Hand,
  cancel: Ban,
};

function sortHandoffs(handoffs) {
  return [...handoffs].sort((a, b) => {
    const priorityA = a.priority === 'urgent' ? 0 : 1;
    const priorityB = b.priority === 'urgent' ? 0 : 1;
    if (priorityA !== priorityB) return priorityA - priorityB;
    return String(a.created_at || '').localeCompare(String(b.created_at || ''));
  });
}

function slotOptionLabel(slot, visitId) {
  const time = SLOT_LABELS[slot.slot_code] || slot.slot_code;
  if (!slot.visit_id) return `${time} — open`;
  if (slot.visit_id === visitId) return `${time} — current slot`;
  const status = scheduleStatusLabel(slot.schedule_status).toLowerCase();
  return `${time} — taken by ${slot.customer_name || `visit #${slot.visit_id}`} (${status})`;
}

function HandoffCard({
  handoff,
  editable,
  draft,
  onDraftChange,
  technicians,
  conflicts,
  index,
}) {
  const visitId = handoff.visit_id;
  const isUrgent = handoff.priority === 'urgent';
  const isOpen = handoff.status === 'open';
  const action = draft?.action || 'keep_held';
  const techId = draft?.technician_id || '';
  const slotCode = draft?.slot || '';
  const note = draft?.note || '';
  const current = { action, technician_id: techId, slot: slotCode, note };

  function patch(next) {
    if (visitId != null) onDraftChange(visitId, { ...current, ...next });
  }

  const selectedTech = technicians.find(
    (tech) => String(tech.technician_id) === String(techId),
  );
  const slotOptions = selectedTech?.slots?.length
    ? selectedTech.slots.map((slot) => ({
        code: slot.slot_code,
        label: slotOptionLabel(slot, visitId),
      }))
    : SLOT_ORDER.map((code) => ({
        code,
        label: SLOT_LABELS[code] || code,
      }));

  return (
    <article
      className={`handoff-card${isUrgent ? ' handoff-urgent' : ''}${
        !isOpen ? ' handoff-resolved' : ''
      }${conflicts.length ? ' handoff-conflict' : ''}`}
      style={{ '--delay': `${Math.min(index, 6) * 50}ms` }}
      aria-labelledby={`handoff-title-${handoff.id}`}
    >
      <header className="handoff-head">
        <div className="handoff-title-wrap">
          <div className="handoff-badges">
            <span className={`badge ${isUrgent ? 'badge-urgent' : 'badge-normal'}`}>
              {isUrgent ? (
                <TriangleAlert size={11} strokeWidth={2.2} aria-hidden="true" />
              ) : (
                <CircleDot size={11} strokeWidth={2.2} aria-hidden="true" />
              )}
              {isUrgent ? 'Urgent' : 'Normal'}
            </span>
            <span className={`badge ${isOpen ? 'badge-open-case' : 'badge-resolved'}`}>
              {isOpen ? (
                <Hourglass size={11} strokeWidth={2.2} aria-hidden="true" />
              ) : (
                <CircleCheck size={11} strokeWidth={2.2} aria-hidden="true" />
              )}
              {isOpen ? 'Open' : 'Resolved'}
            </span>
            <span className="badge badge-reason">
              <Hash size={10} strokeWidth={2.2} aria-hidden="true" />
              {humanizeCode(handoff.reason_code)}
            </span>
          </div>
          <h3 id={`handoff-title-${handoff.id}`}>
            {handoff.customer_name || `Visit #${visitId ?? '?'}`}
            {visitId != null && <span className="handoff-visit">Visit #{visitId}</span>}
          </h3>
        </div>
      </header>

      <div className="handoff-reason-wrap">
        <Quote className="handoff-quote" size={14} strokeWidth={2} aria-hidden="true" />
        <p className="handoff-reason">{handoff.reason}</p>
      </div>
      <p className="handoff-meta">
        <span>
          <Bot size={12} strokeWidth={1.9} aria-hidden="true" />
          Raised by the {handoff.agent} agent
        </span>
        {handoff.created_at && (
          <span>
            <Clock3 size={12} strokeWidth={1.9} aria-hidden="true" />
            {formatTime(handoff.created_at)}
          </span>
        )}
        {handoff.call_id && (
          <span>
            <Phone size={12} strokeWidth={1.9} aria-hidden="true" />
            Call {handoff.call_id}
          </span>
        )}
      </p>

      {!isOpen && (
        <div className="handoff-resolution">
          <span className="resolution-label">Resolution:</span>{' '}
          <strong>{RESOLUTION_LABELS[handoff.resolution] || humanizeCode(handoff.resolution)}</strong>
          {handoff.resolution_note && <p>{handoff.resolution_note}</p>}
        </div>
      )}

      {isOpen && editable && visitId != null && (
        <div className="handoff-controls">
          <fieldset className="action-choice">
            <legend>Dispatcher action for visit #{visitId}</legend>
            <div className="action-options">
              {[
                {
                  value: 'assign',
                  title: 'Assign & book',
                  hint: 'Pick a technician and slot.',
                },
                {
                  value: 'keep_held',
                  title: 'Keep slot held',
                  hint: 'Leave the reservation for now.',
                },
                {
                  value: 'cancel',
                  title: 'Cancel visit',
                  hint: 'Release the slot and mark cancelled.',
                },
              ].map((option) => {
                const OptionIcon = ACTION_ICONS[option.value];
                return (
                  <label
                    key={option.value}
                    className={`action-option${action === option.value ? ' selected' : ''}`}
                  >
                    <input
                      type="radio"
                      name={`action-${handoff.id}`}
                      value={option.value}
                      checked={action === option.value}
                      onChange={() => patch({ action: option.value })}
                    />
                    <span className="action-surface">
                      <span className="action-icon" aria-hidden="true">
                        <OptionIcon size={16} strokeWidth={2} />
                      </span>
                      <span className="action-text">
                        <strong>{option.title}</strong>
                        <small>{option.hint}</small>
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          </fieldset>

          {action === 'assign' && (
            <div className="assign-fields">
              <div className="field">
                <label htmlFor={`tech-${handoff.id}`}>Technician</label>
                <select
                  id={`tech-${handoff.id}`}
                  value={techId}
                  onChange={(event) => patch({ technician_id: event.target.value, slot: '' })}
                >
                  <option value="">Choose technician…</option>
                  {technicians.map((tech) => (
                    <option key={tech.technician_id} value={String(tech.technician_id)}>
                      {tech.technician_name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor={`slot-${handoff.id}`}>Slot</label>
                <select
                  id={`slot-${handoff.id}`}
                  value={slotCode}
                  onChange={(event) => patch({ slot: event.target.value })}
                  disabled={!techId}
                >
                  <option value="">
                    {techId ? 'Choose slot…' : 'Choose a technician first'}
                  </option>
                  {slotOptions.map((option) => (
                    <option key={option.code} value={option.code}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </div>
              <p className="field-hint">
                Slots marked “taken” belong to another visit; choosing one will be rejected as a
                conflict without changing the schedule.
              </p>
            </div>
          )}

          <div className="field note-field">
            <label htmlFor={`note-${handoff.id}`}>Note for the record (optional)</label>
            <input
              id={`note-${handoff.id}`}
              type="text"
              value={note}
              maxLength={300}
              placeholder="e.g. call back tomorrow morning"
              onChange={(event) => patch({ note: event.target.value })}
            />
          </div>

          {conflicts.length > 0 && (
            <ul className="conflict-list" aria-label={`Conflicts for visit #${visitId}`}>
              {conflicts.map((conflict, conflictIndex) => (
                <li key={`${conflict.code}-${conflictIndex}`}>
                  <TriangleAlert size={13} strokeWidth={2.2} aria-hidden="true" />
                  <span>
                    <strong>{humanizeCode(conflict.code)}:</strong> {conflict.message}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {isOpen && !editable && (
        <p className="handoff-waiting">
          <Hourglass size={13} strokeWidth={2} aria-hidden="true" />
          This case stays on the human queue while calls continue. It can be cleared at the
          end-of-day review.
        </p>
      )}
    </article>
  );
}

export default function HandoffsTab({
  run,
  schedule,
  drafts,
  onDraftChange,
  onCommit,
  busy,
  conflicts,
}) {
  if (!run) {
    return (
      <div className="empty-state tab-empty">
        <span className="empty-icon-badge" aria-hidden="true">
          <Headset size={22} strokeWidth={1.7} />
        </span>
        <h3>No human queue yet</h3>
        <p>
          Every case that needs a person will appear here with a one-line reason. Urgent safety
          cases are always shown first.
        </p>
      </div>
    );
  }

  const handoffs = sortHandoffs(run.handoffs || []);
  const open = handoffs.filter((handoff) => handoff.status === 'open');
  const urgentOpen = open.filter((handoff) => handoff.priority === 'urgent').length;
  const isReview = run.status === 'awaiting_review';
  const editable = isReview;
  // Assignment options come from the live schedule board (capacity + what is taken).
  const techList = schedule?.technicians || [];
  const resolvedCount = handoffs.length - open.length;

  return (
    <div className="handoffs-view">
      {isReview && (
        <div className="review-banner">
          <span className="review-banner-icon" aria-hidden="true">
            <ClipboardList size={20} strokeWidth={1.9} />
          </span>
          <div className="review-banner-copy">
            <p className="eyebrow">End-of-day review</p>
            <h3>
              {open.length === 0
                ? 'No open cases — ready to commit'
                : `${open.length} open case${open.length === 1 ? '' : 's'} to clear`}
            </h3>
            <p>
              {open.length === 0
                ? 'All calls are done and nobody is waiting for a human. Commit the day to lock in the final schedule.'
                : 'Choose an action for every open case. Commit applies every decision in one database transaction.'}
            </p>
            {urgentOpen > 0 && (
              <p className="urgent-note">
                <Siren size={14} strokeWidth={2.1} aria-hidden="true" />
                <span>
                  <strong>
                    {urgentOpen} urgent case{urgentOpen === 1 ? '' : 's'}
                  </strong>{' '}
                  at the top of the queue. Urgent safety cases were handed off immediately during
                  the call.
                </span>
              </p>
            )}
          </div>
        </div>
      )}

      {!isReview && run.status === 'completed' && handoffs.length > 0 && (
        <div className="resolved-banner">
          <CircleCheck size={18} strokeWidth={2} aria-hidden="true" />
          <div>
            <p className="eyebrow">Queue cleared</p>
            <p>
              {handoffs.length} human case{handoffs.length === 1 ? '' : 's'} reviewed and resolved
              at the end-of-day pause.
            </p>
          </div>
        </div>
      )}

      {handoffs.length === 0 ? (
        <div className="empty-state tab-empty">
          <span className="empty-icon-badge" aria-hidden="true">
            <Headset size={22} strokeWidth={1.7} />
          </span>
          <h3>No human cases for this day</h3>
          <p>
            {run.status === 'completed'
              ? 'The day was committed without any handoffs.'
              : 'Nothing needs a person right now. If the agent cannot handle a reply safely, the case will be added here.'}
          </p>
        </div>
      ) : (
        <div className="handoff-list" aria-live="polite" aria-relevant="additions">
          {handoffs.map((handoff, index) => {
            const cardConflicts =
              conflicts?.filter(
                (conflict) =>
                  conflict.visit_id != null && conflict.visit_id === handoff.visit_id,
              ) || [];
            return (
              <HandoffCard
                key={handoff.id}
                handoff={handoff}
                editable={editable}
                draft={drafts[handoff.visit_id]}
                onDraftChange={onDraftChange}
                technicians={techList}
                conflicts={cardConflicts}
                index={index}
              />
            );
          })}
        </div>
      )}

      {editable && (
        <div className="commit-bar">
          <div className="commit-copy">
            <h3>Ready to commit?</h3>
            <p>
              {open.length === 0
                ? 'No open cases. The schedule will be committed as it stands.'
                : `${open.length} case${open.length === 1 ? '' : 's'} will be cleared and the schedule updated. If any slot is taken, nothing is applied.`}
              {resolvedCount > 0 ? ` ${resolvedCount} already resolved.` : ''}
            </p>
          </div>
          <button
            type="button"
            className="btn btn-commit"
            onClick={onCommit}
            disabled={busy}
          >
            {busy ? (
              <LoaderCircle className="icon-spin" size={17} aria-hidden="true" />
            ) : (
              <BadgeCheck size={18} strokeWidth={2.1} aria-hidden="true" />
            )}
            {busy ? 'Committing…' : open.length === 0 ? 'Commit day' : 'Commit day & apply schedule'}
          </button>
        </div>
      )}
    </div>
  );
}
