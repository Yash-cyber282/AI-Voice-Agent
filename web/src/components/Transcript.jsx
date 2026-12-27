import { useEffect, useRef } from 'react';
import { Bot, Info, KeyRound, MessageSquareText, PhoneMissed, UserRound } from 'lucide-react';

const ROLE_LABELS = {
  agent: 'Agent',
  customer: 'Customer',
  system: 'System note',
};

const ROLE_ICONS = {
  agent: Bot,
  customer: UserRound,
  system: Info,
};

function Turn({ turn, index }) {
  const role = turn.role || 'system';
  const meta = turn.meta || ROLE_LABELS[role] || role;
  const AvatarIcon = ROLE_ICONS[role] || Info;

  return (
    <li
      className={`turn turn-${role}${turn.current ? ' turn-current' : ''}`}
      style={{ '--turn-delay': `${Math.min(index, 5) * 35}ms` }}
    >
      <span className="turn-avatar" aria-hidden="true">
        <AvatarIcon size={14} strokeWidth={2} />
      </span>
      <div className="turn-bubble">
        <div className="turn-meta">
          <span className="turn-role">{meta}</span>
          {turn.input_type === 'dtmf' && (
            <span className="turn-tag">
              <KeyRound size={10} aria-hidden="true" />
              Key {turn.key || turn.text || '?'}
            </span>
          )}
          {turn.input_type === 'speech' && (
            <span className="turn-tag">
              <MessageSquareText size={10} aria-hidden="true" />
              Speech
            </span>
          )}
          {turn.input_type === 'no_answer' && (
            <span className="turn-tag">
              <PhoneMissed size={10} aria-hidden="true" />
              No answer
            </span>
          )}
          {turn.current && <span className="turn-tag turn-tag-now">Now</span>}
        </div>
        <p className="turn-text">{turn.text}</p>
      </div>
    </li>
  );
}

export default function Transcript({ turns, label = 'Call transcript' }) {
  const endRef = useRef(null);
  const count = turns.length;

  useEffect(() => {
    if (typeof endRef.current?.scrollIntoView === 'function') {
      endRef.current.scrollIntoView({ block: 'nearest' });
    }
  }, [count]);

  return (
    <div
      className="transcript"
      role="log"
      aria-live="polite"
      aria-relevant="additions text"
      aria-label={label}
      tabIndex={0}
    >
      {count === 0 ? (
        <p className="empty-note">The conversation will appear here, one line at a time.</p>
      ) : (
        <ol className="turn-list">
          {turns.map((turn, index) => (
            <Turn key={`${turn.at || 'synthetic'}-${index}-${turn.text.slice(0, 12)}`} turn={turn} index={index} />
          ))}
        </ol>
      )}
      <div ref={endRef} />
    </div>
  );
}
