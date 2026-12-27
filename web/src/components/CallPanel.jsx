import { useEffect, useState } from 'react';
import {
  ArrowRight,
  Bot,
  CalendarDays,
  CircleAlert,
  CircleCheck,
  ClipboardList,
  KeyRound,
  ListChecks,
  LoaderCircle,
  MessageSquareText,
  PhoneCall,
  PhoneIncoming,
  PhoneMissed,
  Send,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import {
  LANGUAGE_LABELS,
  agentForPrompt,
  stepLabel,
} from '../format.js';
import Keypad from './Keypad.jsx';
import StatusLabel from './StatusLabel.jsx';
import Transcript from './Transcript.jsx';

const MAX_SPEECH = 500;

function buildTurns(run, prompt) {
  const turns = [...(run.call?.turns || [])];
  const reply = run.reply;
  // When the next call has just started, keep the previous call's final reply
  // visible above the new greeting. With no active call (review/completed),
  // the finish card shows the reply instead, so avoid repeating it here.
  if (
    run.call &&
    reply &&
    !turns.some((turn) => turn.role === 'agent' && turn.text === reply)
  ) {
    turns.push({ role: 'agent', text: reply, meta: 'Previous reply', at: 'last-reply' });
  }
  if (prompt?.kind === 'input' && prompt.text) {
    const last = turns[turns.length - 1];
    if (!last || last.role !== 'agent' || last.text !== prompt.text) {
      turns.push({ role: 'agent', text: prompt.text, meta: 'Agent', current: true, at: 'now' });
    } else {
      turns[turns.length - 1] = { ...last, current: true, meta: 'Agent' };
    }
  }
  return turns;
}

export default function CallPanel({
  run,
  prompt,
  busy,
  busyLabel,
  onKey,
  onSpeech,
  onNoAnswer,
  onOpenReview,
  onOpenSchedule,
}) {
  const [speech, setSpeech] = useState('');
  const turnId = prompt?.turn_id || '';

  // A new prompt means the previous answer was accepted: clear the text box.
  // (On an error the turn id does not change, so the typed text is kept.)
  useEffect(() => {
    setSpeech('');
  }, [turnId]);

  const inputPrompt = prompt?.kind === 'input' ? prompt : null;
  const isReview = prompt?.kind === 'review';
  const turns = run ? buildTurns(run, inputPrompt) : [];
  const agent = agentForPrompt(prompt);
  const speechLength = speech.trim().length;
  const speechPercent = Math.min(100, (speechLength / MAX_SPEECH) * 100);
  const canSendSpeech = Boolean(inputPrompt) && !busy && speechLength > 0 && speechLength <= MAX_SPEECH;

  function handleSpeechSubmit(event) {
    event.preventDefault();
    if (!canSendSpeech) return;
    onSpeech(speech.trim());
  }

  let title = 'Call simulator';
  let subtitle = 'No day run is loaded yet. Start the day to begin the first call.';

  if (run) {
    if (inputPrompt) {
      title = inputPrompt.customer_name || run.call?.customer_name || 'Customer call';
      const bits = [];
      if (inputPrompt.visit_id != null) bits.push(`Visit #${inputPrompt.visit_id}`);
      if (inputPrompt.attempt != null) bits.push(`Attempt ${inputPrompt.attempt}`);
      if (inputPrompt.purpose === 'offer') bits.push('Waiting-list offer call');
      if (inputPrompt.language) {
        bits.push(LANGUAGE_LABELS[inputPrompt.language] || inputPrompt.language);
      }
      subtitle = bits.join(' · ');
    } else if (isReview) {
      title = 'Calls complete';
      subtitle = 'Clear each human case, then commit the day.';
    } else if (run.status === 'completed') {
      title = 'Day committed';
      subtitle = `The schedule for ${run.visit_date} is final.`;
    } else if (run.status === 'failed') {
      title = 'Run failed';
      subtitle = 'The run stopped before it could finish. Any unhandled case stays with a human.';
    }
  }

  return (
    <section className="panel call-panel" aria-labelledby="call-heading" aria-busy={busy}>
      <header className="panel-header">
        <div>
          <p className="eyebrow">
            <PhoneCall size={13} strokeWidth={2.2} aria-hidden="true" />
            Call panel
          </p>
          <h2 id="call-heading">{title}</h2>
          <p className="panel-subtitle">{subtitle}</p>
        </div>
        {run && <StatusLabel status={run.status} />}
      </header>

      {!run ? (
        <div className="empty-state call-empty">
          <div className="empty-orbit" aria-hidden="true">
            <span className="orbit-ring" />
            <span className="orbit-core">
              <PhoneIncoming size={30} strokeWidth={1.6} />
            </span>
            <span className="orbit-chip orbit-chip-a">
              <CalendarDays size={16} strokeWidth={1.9} />
            </span>
            <span className="orbit-chip orbit-chip-b">
              <ShieldCheck size={16} strokeWidth={1.9} />
            </span>
            <span className="orbit-chip orbit-chip-c">
              <MessageSquareText size={16} strokeWidth={1.9} />
            </span>
          </div>
          <h3>Start the evening-before day run</h3>
          <p>
            The simulator calls each customer once, saves every key press and reply, and pauses
            for a human whenever a case is unclear. Nothing is committed until you review the
            queue.
          </p>
          <p className="empty-hint">
            Pick a date above and choose <strong>Start day run</strong>. No real calls are placed.
          </p>
        </div>
      ) : (
        <>
          <div className="call-topline">
            <div className="call-context">
              {agent && (
                <span className="context-chip">
                  <Bot size={13} strokeWidth={2} aria-hidden="true" />
                  Agent: <strong>{agent}</strong>
                </span>
              )}
              {inputPrompt?.step && (
                <span className="context-chip">
                  <ListChecks size={13} strokeWidth={2} aria-hidden="true" />
                  Step: <strong>{stepLabel(inputPrompt.step)}</strong>
                </span>
              )}
              {inputPrompt?.purpose === 'offer' && (
                <span className="context-chip context-chip-offer">
                  <Sparkles size={13} strokeWidth={2} aria-hidden="true" />
                  Offer call
                </span>
              )}
            </div>
            {run.call?.active && (
              <span className="call-live">
                <span className="live-dot" aria-hidden="true" />
                On call
              </span>
            )}
          </div>

          {turns.length > 0 && (
            <Transcript turns={turns} label="Current call transcript" />
          )}

          {busy && (
            <div className="thinking" role="status" aria-live="polite">
              <span className="spinner" aria-hidden="true" />
              <span>{busyLabel || 'Agent is replying…'}</span>
              <span className="thinking-dots" aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
            </div>
          )}

          {inputPrompt && (
            <div className="call-controls">
              <div className="control-dock">
                <div className="controls-block">
                  <div className="controls-heading">
                    <h3>
                      <KeyRound size={13} strokeWidth={2.2} aria-hidden="true" />
                      Keypad
                    </h3>
                    <span className="controls-hint">Keys 1–3 also work from your keyboard</span>
                  </div>
                  <Keypad options={inputPrompt.options || []} onKey={onKey} disabled={busy} />
                </div>

                <div className="no-answer-row">
                  <button
                    type="button"
                    className="btn btn-no-answer"
                    onClick={onNoAnswer}
                    disabled={busy}
                    title="Log this attempt as no answer (the agent retries once, then hands off)"
                  >
                    <PhoneMissed size={16} strokeWidth={2} aria-hidden="true" />
                    No answer
                  </button>
                  <p className="controls-hint">
                    Logs the attempt, retries once, then keeps the slot held for a human.
                  </p>
                </div>

                <form className="speech-form" onSubmit={handleSpeechSubmit}>
                  <label htmlFor="speech-input" className="controls-heading speech-label">
                    <span>
                      <MessageSquareText size={13} strokeWidth={2.2} aria-hidden="true" />
                      Customer speech
                    </span>
                    <span className="controls-hint">English, हिंदी or Hinglish</span>
                  </label>
                  <div className="speech-row">
                    <div className="speech-input-wrap">
                      <MessageSquareText
                        className="speech-input-icon"
                        size={16}
                        strokeWidth={1.9}
                        aria-hidden="true"
                      />
                      <input
                        id="speech-input"
                        className="speech-input"
                        type="text"
                        value={speech}
                        onChange={(event) => setSpeech(event.target.value)}
                        maxLength={MAX_SPEECH}
                        placeholder="Type what the customer says…"
                        disabled={busy}
                        autoComplete="off"
                      />
                    </div>
                    <button type="submit" className="btn btn-primary" disabled={!canSendSpeech}>
                      {busy ? (
                        <LoaderCircle className="icon-spin" size={16} aria-hidden="true" />
                      ) : (
                        <Send size={16} strokeWidth={2.1} aria-hidden="true" />
                      )}
                      Send speech
                    </button>
                  </div>
                  <span
                    className="speech-progress"
                    aria-hidden="true"
                    style={{ '--speech-fill': `${speechPercent}%` }}
                  />
                  <div className="speech-meta">
                    <span>
                      {speechLength} / {MAX_SPEECH} characters
                    </span>
                    <span>Enter sends · spoken commands never change rules</span>
                  </div>
                </form>
              </div>
            </div>
          )}

          {isReview && (
            <div className="call-finish">
              <div className="finish-card finish-card-review">
                <span className="finish-icon" aria-hidden="true">
                  <ClipboardList size={20} strokeWidth={1.9} />
                </span>
                <div className="finish-copy">
                  <h3>Review and commit</h3>
                  <p>
                    All calls are done. Every open case needs a dispatcher decision before the
                    schedule is committed.
                  </p>
                </div>
                <button type="button" className="btn btn-primary" onClick={onOpenReview}>
                  Open Needs a human
                  <ArrowRight size={15} aria-hidden="true" />
                </button>
              </div>
            </div>
          )}

          {run.status === 'completed' && (
            <div className="call-finish">
              <div className="finish-card finish-card-done">
                <span className="finish-icon" aria-hidden="true">
                  <CircleCheck size={20} strokeWidth={1.9} />
                </span>
                <div className="finish-copy">
                  <h3>Schedule committed</h3>
                  {run.reply && <p className="finish-reply">{run.reply}</p>}
                  <p className="finish-hint">The final schedule is in the Schedule tab.</p>
                </div>
                <button type="button" className="btn btn-primary" onClick={onOpenSchedule}>
                  View schedule
                  <ArrowRight size={15} aria-hidden="true" />
                </button>
              </div>
            </div>
          )}

          {run.status === 'failed' && (
            <div className="call-finish">
              <div className="finish-card finish-card-failed">
                <span className="finish-icon" aria-hidden="true">
                  <CircleAlert size={20} strokeWidth={1.9} />
                </span>
                <div className="finish-copy">
                  <h3>Run failed</h3>
                  <p>{run.reply || 'The run stopped unexpectedly. Nothing further was sent.'}</p>
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
