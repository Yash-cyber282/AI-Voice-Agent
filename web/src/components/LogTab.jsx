import {
  BadgeCheck,
  BookOpenText,
  Clock3,
  GitBranch,
  History,
  ListChecks,
  PhoneCall,
  TriangleAlert,
  Wrench,
} from 'lucide-react';
import { formatTime, humanizeCode } from '../format.js';

const AGENT_LABELS = {
  calling: 'Calling agent',
  detail: 'Detail agent',
  decision: 'Decision agent',
  faq: 'FAQ / RAG',
  review: 'Review & commit',
};

const AGENT_ICONS = {
  calling: PhoneCall,
  detail: Wrench,
  decision: GitBranch,
  faq: BookOpenText,
  review: BadgeCheck,
};

export default function LogTab({ run }) {
  if (!run) {
    return (
      <div className="empty-state tab-empty">
        <span className="empty-icon-badge" aria-hidden="true">
          <ListChecks size={22} strokeWidth={1.7} />
        </span>
        <h3>No decisions logged yet</h3>
        <p>
          Every rule decision, routing step, handoff and schedule change is recorded here with a
          reason code and a one-line explanation.
        </p>
      </div>
    );
  }

  const entries = [...(run.log || [])].reverse();

  if (entries.length === 0) {
    return (
      <div className="empty-state tab-empty">
        <span className="empty-icon-badge" aria-hidden="true">
          <ListChecks size={22} strokeWidth={1.7} />
        </span>
        <h3>The log is empty</h3>
        <p>Decisions will appear as soon as the day run starts handling calls.</p>
      </div>
    );
  }

  return (
    <div className="log-view">
      <p className="log-intro">
        <History size={14} strokeWidth={2} aria-hidden="true" />
        Showing the newest entry first · {entries.length} recorded decision
        {entries.length === 1 ? '' : 's'}
      </p>
      <ol className="log-list" aria-label="Decision log">
        {entries.map((entry, index) => {
          const AgentIcon = AGENT_ICONS[entry.agent] || ListChecks;
          return (
            <li
              className={`log-entry log-entry-${entry.agent || 'other'}`}
              style={{ '--delay': `${Math.min(index, 8) * 35}ms` }}
              key={entry.seq}
            >
              <div className="log-seq" aria-hidden="true">
                #{entry.seq}
              </div>
              <div className="log-body">
                <div className="log-top">
                  <span className={`badge badge-agent badge-agent-${entry.agent}`}>
                    <AgentIcon size={11} strokeWidth={2.1} aria-hidden="true" />
                    {AGENT_LABELS[entry.agent] || humanizeCode(entry.agent)}
                  </span>
                  <span className="log-decision">{humanizeCode(entry.decision)}</span>
                  <span className="log-code">{humanizeCode(entry.reason_code)}</span>
                  {entry.sent_to_human && (
                    <span className="badge badge-human">
                      <TriangleAlert size={11} strokeWidth={2.1} aria-hidden="true" />
                      Sent to human
                    </span>
                  )}
                  {entry.visit_id != null && (
                    <span className="log-visit">Visit #{entry.visit_id}</span>
                  )}
                  <time className="log-time" dateTime={entry.at} title={entry.at}>
                    <Clock3 size={11} strokeWidth={1.9} aria-hidden="true" />
                    {formatTime(entry.at)}
                  </time>
                </div>
                <p className="log-reason">{entry.reason}</p>
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
