import { useState } from 'react';
import { CalendarClock, Check, Ellipsis, X } from 'lucide-react';

const OTHER_KEYS = ['4', '5', '6', '7', '8', '9', '*', '0', '#'];
const PRIMARY_KEYS = ['1', '2', '3'];
const KEY_ICONS = { 1: Check, 2: X, 3: CalendarClock };

export default function Keypad({ options = [], onKey, disabled }) {
  const [showOther, setShowOther] = useState(false);
  const optionByKey = Object.fromEntries(options.map((option) => [option.key, option.label]));

  return (
    <div className="keypad" aria-label="Keypad">
      <div className="keypad-row">
        {PRIMARY_KEYS.map((key) => {
          const KeyIcon = KEY_ICONS[key];
          return (
            <button
              key={key}
              type="button"
              className="key key-primary"
              onClick={() => onKey(key)}
              disabled={disabled}
              aria-label={
                optionByKey[key] ? `Press ${key}: ${optionByKey[key]}` : `Press key ${key}`
              }
            >
              <span className="key-top">
                <span className="key-number">{key}</span>
                <KeyIcon className="key-glyph" size={16} strokeWidth={2.4} aria-hidden="true" />
              </span>
              <span className="key-label">{optionByKey[key] || 'Press key'}</span>
            </button>
          );
        })}
        <button
          type="button"
          className="key key-other"
          onClick={() => setShowOther((open) => !open)}
          disabled={disabled}
          aria-expanded={showOther}
          aria-controls="other-keys"
        >
          <span className="key-top">
            <span className="key-number">…</span>
            <Ellipsis className="key-glyph" size={16} strokeWidth={2.4} aria-hidden="true" />
          </span>
          <span className="key-label">{showOther ? 'Hide keys' : 'Other key'}</span>
        </button>
      </div>
      {showOther && (
        <div className="other-keys" id="other-keys" aria-label="Other keypad keys">
          {OTHER_KEYS.map((key) => (
            <button
              key={key}
              type="button"
              className="key key-small"
              onClick={() => onKey(key)}
              disabled={disabled}
              aria-label={`Press key ${key}`}
            >
              {key}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
