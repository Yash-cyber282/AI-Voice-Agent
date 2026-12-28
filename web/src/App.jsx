import { useEffect, useRef, useState } from 'react';
import {
  ArrowRight,
  Ban,
  Bot,
  CalendarDays,
  CircleAlert,
  CircleCheck,
  CornerDownLeft,
  Database,
  Hash,
  Headset,
  Info,
  LayoutDashboard,
  LoaderCircle,
  PhoneCall,
  Play,
  Radio,
  RotateCcw,
  ScrollText,
  ShieldCheck,
  TriangleAlert,
  Users,
  Waypoints,
  X,
} from 'lucide-react';
import { getRun, getSchedule, startRun, submitInput, submitReview } from './api.js';
import svaraLogo from './assets/svara-logo.png';
import AnimatedNumber from './components/AnimatedNumber.jsx';
import CallPanel from './components/CallPanel.jsx';
import HandoffsTab from './components/HandoffsTab.jsx';
import LogTab from './components/LogTab.jsx';
import ScheduleGrid from './components/ScheduleGrid.jsx';
import {
  agentForPrompt,
  isActiveStatus,
  stepLabel,
  tomorrowIso,
} from './format.js';

const RUN_STORAGE_KEY = 'shramii.activeRunId';
const EMPTY_REVIEW_DRAFT = {
  action: 'keep_held',
  technician_id: '',
  slot: '',
  note: '',
};

const TABS = [
  { id: 'schedule', label: 'Schedule', Icon: CalendarDays },
  { id: 'needs-human', label: 'Needs a human', Icon: Headset },
  { id: 'log', label: 'Log', Icon: ScrollText },
];

function readSavedRunId() {
  try {
    return localStorage.getItem(RUN_STORAGE_KEY);
  } catch {
    return null;
  }
}

function rememberRunId(runId) {
  try {
    if (runId) localStorage.setItem(RUN_STORAGE_KEY, runId);
    else localStorage.removeItem(RUN_STORAGE_KEY);
  } catch {
    // Storage can be unavailable (private mode); the UI still works for this tab.
  }
}

function detailMessages(details) {
  if (!Array.isArray(details)) return [];
  return details
    .map((item) => {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object') return item.message || item.msg || '';
      return '';
    })
    .filter(Boolean);
}

function Ambient() {
  return (
    <div className="ambient" aria-hidden="true">
      <span className="ambient-orb ambient-orb-a" />
      <span className="ambient-orb ambient-orb-b" />
      <span className="ambient-orb ambient-orb-c" />
    </div>
  );
}

function LoadingSkeleton() {
  return (
    <div className="skeleton-shell" role="status" aria-live="polite">
      <div className="skeleton-topbar">
        <div className="skeleton-brand">
          <span className="sk sk-mark" />
          <div className="skeleton-stack">
            <span className="sk sk-line sk-w-70" />
            <span className="sk sk-line sk-title sk-w-180" />
            <span className="sk sk-line sk-w-220" />
          </div>
        </div>
        <span className="sk sk-control" />
      </div>
      <div className="skeleton-grid">
        <div className="skeleton-panel">
          <div className="skeleton-row">
            <div className="skeleton-stack">
              <span className="sk sk-line sk-w-60" />
              <span className="sk sk-line sk-title sk-w-160" />
            </div>
            <span className="sk sk-pill" />
          </div>
          <span className="sk sk-block" />
          <div className="skeleton-row">
            <span className="sk sk-button" />
            <span className="sk sk-button" />
          </div>
        </div>
        <div className="skeleton-panel">
          <div className="skeleton-row">
            <div className="skeleton-stack">
              <span className="sk sk-line sk-w-80" />
              <span className="sk sk-line sk-title sk-w-140" />
            </div>
            <span className="sk sk-pill" />
          </div>
          <div className="skeleton-tiles">
            <span className="sk sk-tile" />
            <span className="sk sk-tile" />
            <span className="sk sk-tile" />
            <span className="sk sk-tile" />
          </div>
          <span className="sk sk-block sk-block-tall" />
        </div>
      </div>
      <p className="skeleton-status">
        <span className="spinner" aria-hidden="true" />
        Loading the simulator…
      </p>
    </div>
  );
}

export default function App() {
  const [visitDate, setVisitDate] = useState(tomorrowIso);
  const [run, setRun] = useState(null);
  const [schedule, setSchedule] = useState(null);
  const [scheduleStatus, setScheduleStatus] = useState('idle'); // idle | loading | ready | error
  const [scheduleError, setScheduleError] = useState(null);
  const [activeTab, setActiveTab] = useState('schedule');
  const [busy, setBusy] = useState(null); // null | start | reply | review | load | refresh
  const [busyLabel, setBusyLabel] = useState('');
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [reviewDrafts, setReviewDrafts] = useState({});
  const [initialLoading, setInitialLoading] = useState(Boolean(readSavedRunId()));
  const scheduleRequest = useRef(0);
  const runRef = useRef(run);
  const draftsRef = useRef(reviewDrafts);

  runRef.current = run;
  draftsRef.current = reviewDrafts;

  // -- data loading -------------------------------------------------------

  async function loadSchedule(date) {
    const requestId = ++scheduleRequest.current;
    setSchedule((previous) => (previous && previous.date === date ? previous : null));
    setScheduleStatus('loading');
    setScheduleError(null);
    try {
      const board = await getSchedule(date);
      if (requestId !== scheduleRequest.current) return;
      setSchedule(board);
      setScheduleStatus('ready');
    } catch (err) {
      if (requestId !== scheduleRequest.current) return;
      setScheduleError(err);
      setScheduleStatus('error');
    }
  }

  function mergeReviewDrafts(nextRun) {
    setReviewDrafts((previous) => {
      const open = (nextRun?.handoffs || []).filter(
        (handoff) => handoff.status === 'open' && handoff.visit_id != null,
      );
      if (open.length === 0) return {};
      const next = {};
      for (const handoff of open) {
        const key = String(handoff.visit_id);
        next[key] = previous[key] || { ...EMPTY_REVIEW_DRAFT };
      }
      return next;
    });
  }

  function applyRun(nextRun) {
    setRun(nextRun);
    if (nextRun?.visit_date) setVisitDate(nextRun.visit_date);
    rememberRunId(nextRun?.run_id || null);
    mergeReviewDrafts(nextRun);
    if (nextRun?.visit_date) loadSchedule(nextRun.visit_date);
  }

  function clearRun() {
    setRun(null);
    setReviewDrafts({});
    rememberRunId(null);
    setSchedule(null);
    setScheduleStatus('idle');
    setScheduleError(null);
    setActiveTab('schedule');
  }

  async function loadRunById(runId) {
    setBusy('load');
    setBusyLabel('Loading the run…');
    setError(null);
    setNotice(null);
    try {
      const next = await getRun(runId);
      applyRun(next);
      if (next.status === 'awaiting_review') setActiveTab('needs-human');
      return next;
    } catch (err) {
      if (err.status === 404) {
        clearRun();
        setNotice('That run no longer exists, so the simulator was reset. You can start a new day run.');
        return null;
      }
      setError({
        code: err.code,
        title: 'Could not open the run',
        message: err.message,
        hint: 'Check that the API is running and try again.',
        actionLabel: 'Retry',
        onAction: () => loadRunById(runId),
      });
      return null;
    } finally {
      setBusy(null);
      setBusyLabel('');
    }
  }

  async function refreshRun(runId, { quiet = false } = {}) {
    if (!quiet) {
      setBusy('refresh');
      setBusyLabel('Refreshing the run…');
      setError(null);
      setNotice(null);
    }
    try {
      const next = await getRun(runId);
      applyRun(next);
      return next;
    } catch (err) {
      if (err.status === 404) {
        clearRun();
        return null;
      }
      if (!quiet) {
        setError({
          code: err.code,
          title: 'Could not refresh the run',
          message: err.message,
          hint: 'Check that the API is running, then refresh again. Nothing was changed.',
          actionLabel: 'Retry',
          onAction: () => refreshRun(runId),
        });
      }
      return null;
    } finally {
      if (!quiet) {
        setBusy(null);
        setBusyLabel('');
      }
    }
  }

  // Restore the last opened run (active or completed) after a page refresh.
  useEffect(() => {
    let ignore = false;
    const saved = readSavedRunId();
    if (!saved) {
      setInitialLoading(false);
      return undefined;
    }
    (async () => {
      try {
        const next = await getRun(saved);
        if (ignore) return;
        applyRun(next);
        if (next.status === 'awaiting_review') setActiveTab('needs-human');
      } catch (err) {
        if (ignore) return;
        if (err.status === 404) {
          rememberRunId(null);
        } else {
          setError({
            code: err.code,
            title: 'Could not restore the saved run',
            message: err.message,
            hint: 'You can start a new day run, or retry opening the saved one.',
            actionLabel: 'Retry',
            onAction: () => loadRunById(saved),
          });
        }
      } finally {
        if (!ignore) setInitialLoading(false);
      }
    })();
    return () => {
      ignore = true;
    };
    // Run once on mount; the functions used here only touch setters and refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // -- starting a run -----------------------------------------------------

  async function performStart(date) {
    setBusy('start');
    setBusyLabel('Starting the day run…');
    setError(null);
    setNotice(null);
    try {
      const next = await startRun(date);
      applyRun(next);
      setActiveTab('schedule');
      setNotice(
        `Day run started for ${next.visit_date}. ${next.progress.total} visits are queued — answer the first call on the left.`,
      );
    } catch (err) {
      if (err.code === 'ACTIVE_RUN_EXISTS' && err.details?.run_id) {
        const activeId = err.details.run_id;
        setError({
          code: err.code,
          title: 'A day run is already active',
          message: err.message,
          hint: 'Finish or commit that run before starting another date. You can open it here.',
          actionLabel: 'Open active run',
          onAction: () => loadRunById(activeId),
        });
      } else if (err.code === 'RUN_ALREADY_COMMITTED' && err.details?.run_id) {
        const doneId = err.details.run_id;
        setError({
          code: err.code,
          title: 'That day is already committed',
          message: err.message,
          hint: 'Each visit date gets one day run. Pick another date above to run a new day, or open the committed run.',
          actionLabel: 'Open committed run',
          onAction: () => loadRunById(doneId),
        });
      } else {
        setError({
          code: err.code,
          title: 'Could not start the day run',
          message: err.message,
          details: err.details,
          hint:
            err.code === 'VALIDATION_ERROR'
              ? 'Choose a valid visit date and try again.'
              : 'Nothing was changed if the server refused the request. Retrying is safe: if a run was created, you will be offered to open it.',
          actionLabel: 'Retry',
          onAction: () => performStart(date),
        });
      }
    } finally {
      setBusy(null);
      setBusyLabel('');
    }
  }

  function handleStart(event) {
    event?.preventDefault();
    if (busy) return;
    performStart(visitDate);
  }

  // -- answering a call ---------------------------------------------------

  async function handleInputError(err, runId, retry) {
    const movedOn =
      err.code === 'STALE_TURN' ||
      err.code === 'RUN_NOT_AWAITING_INPUT' ||
      err.code === 'RUN_AWAITING_REVIEW';
    if (movedOn) {
      const current = await refreshRun(runId, { quiet: true });
      const awaitingReview =
        current?.status === 'awaiting_review' || err.code === 'RUN_AWAITING_REVIEW';
      if (awaitingReview) setActiveTab('needs-human');
      setError({
        code: err.code,
        title:
          err.code === 'STALE_TURN'
            ? 'That prompt is out of date'
            : awaitingReview
              ? 'Calls are complete — review is waiting'
              : 'The run has moved on',
        message: err.message,
        hint: current
          ? awaitingReview
            ? 'The simulator refreshed to the dispatcher review. The open cases are listed under Needs a human; nothing was cancelled automatically.'
            : 'The simulator refreshed to the latest prompt, so no answer was applied twice. If a call was interrupted, the case stays with a human; nothing is cancelled automatically.'
          : 'Could not refresh the run automatically. Refresh to see the current state; no answer was applied twice.',
        actionLabel: current ? null : 'Refresh run',
        onAction: current ? null : () => refreshRun(runId),
      });
      return;
    }

    const network = err.status === 0;
    const serverError = err.status >= 500;
    setError({
      code: err.code,
      title: network
        ? 'Connection problem'
        : serverError
          ? 'Server error while answering'
          : 'Answer not accepted',
      message: err.message,
      details: err.details,
      hint:
        network || serverError
          ? 'The server may not have received that answer. If a call was in progress, the case stays with a human — nothing is cancelled automatically. Retrying reuses the same turn, so it cannot be applied twice.'
          : 'Nothing was recorded for that answer. Check it and try again; if the case cannot be handled, it stays on the human queue.',
      actionLabel: 'Retry',
      onAction: retry,
    });
  }

  async function performInput(payload) {
    const currentRun = runRef.current;
    const prompt = currentRun?.prompt;
    if (!currentRun || !prompt || prompt.kind !== 'input') return;
    const runId = currentRun.run_id;
    const body = { turn_id: prompt.turn_id, type: payload.type };
    if (payload.type !== 'no_answer') body.value = payload.value;

    setBusy('reply');
    setBusyLabel('Agent is replying…');
    setError(null);
    setNotice(null);
    try {
      const next = await submitInput(runId, body);
      const enteringReview = next.status === 'awaiting_review';
      applyRun(next);
      if (enteringReview) {
        setActiveTab('needs-human');
        setNotice('All calls are complete. Clear the open human cases, then commit the day.');
      }
    } catch (err) {
      await handleInputError(err, runId, () => performInput(payload));
    } finally {
      setBusy(null);
      setBusyLabel('');
    }
  }

  function handleKey(key) {
    if (busy) return;
    performInput({ type: 'dtmf', value: String(key) });
  }

  function handleSpeech(text) {
    if (busy) return;
    performInput({ type: 'speech', value: text });
  }

  function handleNoAnswer() {
    if (busy) return;
    performInput({ type: 'no_answer' });
  }

  // Keyboard shortcuts: 1, 2 and 3 answer the current prompt unless the user
  // is typing in a field or holding a modifier.
  useEffect(() => {
    function onKeyDown(event) {
      if (busy) return;
      const prompt = runRef.current?.prompt;
      if (!prompt || prompt.kind !== 'input') return;
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.repeat) {
        return;
      }
      const target = event.target;
      if (target instanceof HTMLElement) {
        const tag = target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) {
          return;
        }
      }
      if (event.key.length === 1 && event.key >= '1' && event.key <= '3') {
        event.preventDefault();
        performInput({ type: 'dtmf', value: event.key });
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  });

  // -- dispatcher review --------------------------------------------------

  function handleDraftChange(visitId, nextDraft) {
    setReviewDrafts((previous) => ({ ...previous, [visitId]: nextDraft }));
    setError((previous) => {
      if (!previous) return previous;
      if (previous.code === 'REVIEW_INCOMPLETE') return null;
      if (previous.code !== 'REVIEW_CONFLICT' && previous.onAction) return null;
      return previous;
    });
  }

  async function commitReview() {
    const currentRun = runRef.current;
    if (!currentRun) return;
    const runId = currentRun.run_id;
    const open = (currentRun.handoffs || []).filter((handoff) => handoff.status === 'open');
    const currentDrafts = draftsRef.current;
    const actions = [];
    const seenVisits = new Set();

    for (const handoff of open) {
      const visitId = handoff.visit_id;
      if (visitId == null) {
        setError({
          code: 'REVIEW_INCOMPLETE',
          title: 'Cannot submit the review',
          message: 'An open human case has no linked visit, so it cannot be included in the review.',
          hint: 'Leave that case on the queue and refresh the run before committing.',
        });
        return;
      }
      if (seenVisits.has(visitId)) continue;
      seenVisits.add(visitId);
      const draft = currentDrafts[visitId] || EMPTY_REVIEW_DRAFT;
      const action = draft.action || 'keep_held';
      if (action === 'assign' && (!draft.technician_id || !draft.slot)) {
        setActiveTab('needs-human');
        setError({
          code: 'REVIEW_INCOMPLETE',
          title: `Choose a technician and slot for visit #${visitId}`,
          message: 'The Assign & book action needs both fields before the review can be submitted.',
          hint: 'Pick a technician and a slot on that case, then commit again.',
        });
        return;
      }
      const item = { visit_id: visitId, action };
      if (draft.note?.trim()) item.note = draft.note.trim();
      if (action === 'assign') {
        item.technician_id = Number(draft.technician_id);
        item.slot = draft.slot;
      }
      actions.push(item);
    }

    setBusy('review');
    setBusyLabel('Committing the schedule…');
    setError(null);
    setNotice(null);
    try {
      const next = await submitReview(runId, actions);
      applyRun(next);
      setActiveTab('schedule');
      setNotice('Day committed. The final schedule is on the Schedule tab.');
    } catch (err) {
      if (err.code === 'REVIEW_CONFLICT') {
        const current = await refreshRun(runId, { quiet: true });
        setActiveTab('needs-human');
        setError({
          code: err.code,
          title: 'Review conflict — nothing was changed',
          message: err.message || 'Those review actions conflict with the current schedule.',
          details: Array.isArray(err.details) ? err.details : [],
          hint: 'The batch was rejected as a whole and the database was rolled back. Adjust the highlighted case(s) and commit again.',
          actionLabel: current ? null : 'Refresh run',
          onAction: current ? null : () => refreshRun(runId),
        });
        return;
      }
      const movedOn =
        err.code === 'RUN_NOT_AWAITING_REVIEW' ||
        err.code === 'STALE_TURN' ||
        err.code === 'RUN_NOT_AWAITING_INPUT';
      if (movedOn) {
        const current = await refreshRun(runId, { quiet: true });
        setError({
          code: err.code,
          title: 'The run has moved on',
          message: err.message,
          hint: current
            ? 'The simulator refreshed to the latest state. Nothing was committed twice.'
            : 'Could not refresh automatically. Refresh to see the current state before committing again.',
          actionLabel: current ? null : 'Refresh run',
          onAction: current ? null : () => refreshRun(runId),
        });
        if (current?.status === 'completed') setActiveTab('schedule');
        return;
      }
      setError({
        code: err.code,
        title: 'Could not commit the review',
        message: err.message,
        details: err.details,
        hint: 'If the server rejected the batch, nothing was applied. Retrying re-sends your current decisions; a slot conflict will be shown on the affected case.',
        actionLabel: 'Retry commit',
        onAction: () => commitReview(),
      });
    } finally {
      setBusy(null);
      setBusyLabel('');
    }
  }

  // -- derived values -----------------------------------------------------

  const prompt = run?.prompt || null;
  const inputPrompt = prompt?.kind === 'input' ? prompt : null;
  const currentAgent = run ? agentForPrompt(prompt) : null;
  const active = isActiveStatus(run?.status);
  const handoffs = run?.handoffs || [];
  const openHandoffs = handoffs.filter((handoff) => handoff.status === 'open');
  const urgentOpen = openHandoffs.filter((handoff) => handoff.priority === 'urgent').length;
  const reviewConflicts =
    error?.code === 'REVIEW_CONFLICT' && Array.isArray(error.details) ? error.details : [];
  const errorMessage = String(error?.message || '').trim();
  const errorDetails = detailMessages(error?.details).filter(
    (message) => message.trim() !== errorMessage,
  );
  const progress = run?.progress;
  const callPercent =
    progress && progress.total > 0
      ? Math.min(100, Math.round((progress.called / progress.total) * 100))
      : 0;

  if (initialLoading) {
    return (
      <div className="app app-loading">
        <Ambient />
        <LoadingSkeleton />
      </div>
    );
  }

  function handleTabKeyDown(event, index) {
    let nextIndex = null;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % TABS.length;
    else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + TABS.length) % TABS.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = TABS.length - 1;
    if (nextIndex == null) return;
    event.preventDefault();
    const nextTab = TABS[nextIndex].id;
    setActiveTab(nextTab);
    requestAnimationFrame(() => {
      document.getElementById(`tab-${nextTab}`)?.focus();
    });
  }

  return (
    <>
      <Ambient />
      <div className="app">
        <header className="topbar">
          <div className="topbar-art" aria-hidden="true">
            <span />
            <span />
            <span />
          </div>
          <div className="brand">
            <h1 className="brand-logo">
              <img src={svaraLogo} alt="SVARA, AI Voice Operations" width="670" height="245" />
            </h1>
          </div>

          <form className="run-controls" onSubmit={handleStart} aria-label="Start a day run">
            <label className="date-field" htmlFor="visit-date">
              <span className="date-field-label">
                <CalendarDays size={12} strokeWidth={2.2} aria-hidden="true" />
                Visit date
              </span>
              <input
                id="visit-date"
                type="date"
                value={visitDate}
                onChange={(event) => setVisitDate(event.target.value)}
                disabled={Boolean(busy) || active}
              />
            </label>
            <button
              type="submit"
              className="btn btn-start"
              disabled={Boolean(busy) || active}
              title={
                active
                  ? 'Finish or commit the active run before starting another one.'
                  : 'Start a fresh day run for this date'
              }
            >
              {busy === 'start' ? (
                <LoaderCircle className="icon-spin" size={16} aria-hidden="true" />
              ) : active ? (
                <Radio size={16} strokeWidth={2.1} aria-hidden="true" />
              ) : (
                <Play size={15} strokeWidth={2.2} fill="currentColor" aria-hidden="true" />
              )}
              {busy === 'start' ? 'Starting…' : active ? 'Run in progress' : 'Start day run'}
            </button>
          </form>
        </header>

        {notice && (
          <div className="banner banner-notice" role="status">
            <span className="banner-icon" aria-hidden="true">
              <Info size={17} strokeWidth={2.1} />
            </span>
            <div className="banner-body">
              <p>{notice}</p>
            </div>
            <div className="banner-actions">
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => setNotice(null)}
              >
                <X size={14} strokeWidth={2.2} aria-hidden="true" />
                Dismiss
              </button>
            </div>
          </div>
        )}

        {error && (
          <div className="banner banner-error" role="alert">
            <span className="banner-icon" aria-hidden="true">
              <TriangleAlert size={17} strokeWidth={2.1} />
            </span>
            <div className="banner-body">
              <strong>{error.title || 'Something went wrong'}</strong>
              {error.message && <p>{error.message}</p>}
              {errorDetails.length > 0 && (
                <ul className="banner-details">
                  {errorDetails.map((message, index) => (
                    <li key={`${message}-${index}`}>{message}</li>
                  ))}
                </ul>
              )}
              {error.hint && <p className="banner-hint">{error.hint}</p>}
            </div>
            <div className="banner-actions">
              {error.onAction && (
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => {
                    const action = error.onAction;
                    setError(null);
                    action();
                  }}
                >
                  {/retry|refresh/i.test(error.actionLabel || '') ? (
                    <RotateCcw size={14} strokeWidth={2.1} aria-hidden="true" />
                  ) : (
                    <ArrowRight size={14} strokeWidth={2.1} aria-hidden="true" />
                  )}
                  {error.actionLabel || 'Retry'}
                </button>
              )}
              <button
                type="button"
                className="btn btn-ghost btn-small"
                onClick={() => setError(null)}
              >
                <X size={14} strokeWidth={2.2} aria-hidden="true" />
                Dismiss
              </button>
            </div>
          </div>
        )}

        <main className="layout">
          <CallPanel
            run={run}
            prompt={prompt}
            busy={Boolean(busy)}
            busyLabel={busyLabel}
            onKey={handleKey}
            onSpeech={handleSpeech}
            onNoAnswer={handleNoAnswer}
            onOpenReview={() => setActiveTab('needs-human')}
            onOpenSchedule={() => setActiveTab('schedule')}
          />

          <section className="panel workspace" aria-label="Day workspace" aria-busy={Boolean(busy)}>
            <header className="workspace-head">
              <div className="workspace-title">
                <p className="eyebrow">
                  <LayoutDashboard size={13} strokeWidth={2.2} aria-hidden="true" />
                  Day workspace
                </p>
                {run ? (
                  <>
                    <h2>{run.visit_date}</h2>
                    <p className="workspace-runid">
                      <Hash size={12} strokeWidth={2.2} aria-hidden="true" />
                      Run {run.run_id}
                    </p>
                  </>
                ) : (
                  <h2>No run loaded</h2>
                )}
              </div>
              {run && (
                <div className="day-progress" aria-label="Day progress">
                  <div className="day-progress-head">
                    <span>Call progress</span>
                    <strong>
                      <AnimatedNumber value={run.progress.called} /> of {run.progress.total}{' '}
                      called
                    </strong>
                  </div>
                  <div className="progress-track" aria-hidden="true">
                    <span className="progress-fill" style={{ width: `${callPercent}%` }} />
                  </div>
                </div>
              )}
            </header>

            {run && (
              <>
                <div className="stat-grid" aria-label="Day statistics">
                  <div className="stat-tile stat-tile-teal">
                    <span className="stat-icon" aria-hidden="true">
                      <Users size={16} strokeWidth={2} />
                    </span>
                    <span className="stat-copy">
                      <AnimatedNumber className="stat-value" value={run.progress.total} />
                      <span className="stat-label">total visits</span>
                    </span>
                  </div>
                  <div className="stat-tile stat-tile-green">
                    <span className="stat-icon" aria-hidden="true">
                      <CircleCheck size={16} strokeWidth={2} />
                    </span>
                    <span className="stat-copy">
                      <AnimatedNumber className="stat-value" value={run.progress.confirmed} />
                      <span className="stat-label">confirmed</span>
                    </span>
                  </div>
                  <div className="stat-tile stat-tile-slate">
                    <span className="stat-icon" aria-hidden="true">
                      <Ban size={16} strokeWidth={2} />
                    </span>
                    <span className="stat-copy">
                      <AnimatedNumber className="stat-value" value={run.progress.cancelled} />
                      <span className="stat-label">cancelled</span>
                    </span>
                  </div>
                  <div className={`stat-tile ${urgentOpen > 0 ? 'stat-tile-danger' : 'stat-tile-amber'}`}>
                    <span className="stat-icon" aria-hidden="true">
                      <Headset size={16} strokeWidth={2} />
                    </span>
                    <span className="stat-copy">
                      <AnimatedNumber className="stat-value" value={run.progress.handoffs_open} />
                      <span className="stat-label">open human</span>
                    </span>
                  </div>
                </div>

                <div className="agent-strip" aria-label="Current routing state">
                  <span className="agent-strip-item">
                    <span className="strip-icon" aria-hidden="true">
                      <Bot size={14} strokeWidth={2} />
                    </span>
                    <span className="strip-copy">
                      <span className="strip-label">Current agent</span>
                      <strong>{currentAgent || '—'}</strong>
                    </span>
                  </span>
                  <span className="agent-strip-item">
                    <span className="strip-icon" aria-hidden="true">
                      <Waypoints size={14} strokeWidth={2} />
                    </span>
                    <span className="strip-copy">
                      <span className="strip-label">State</span>
                      <strong>
                        {run.status === 'completed'
                          ? 'Committed'
                          : run.status === 'failed'
                            ? 'Failed'
                            : stepLabel(prompt?.step || '') || '—'}
                      </strong>
                    </span>
                  </span>
                  {prompt?.turn_id && (
                    <span className="agent-strip-item agent-strip-turn">
                      <span className="strip-icon" aria-hidden="true">
                        <Hash size={14} strokeWidth={2} />
                      </span>
                      <span className="strip-copy">
                        <span className="strip-label">Turn</span>
                        <code>{prompt.turn_id}</code>
                      </span>
                    </span>
                  )}
                </div>
              </>
            )}

            <div className="tabs" role="tablist" aria-label="Workspace views">
              {TABS.map((tab, index) => {
                const selected = activeTab === tab.id;
                const TabIcon = tab.Icon;
                return (
                  <button
                    key={tab.id}
                    id={`tab-${tab.id}`}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    aria-controls={`panel-${tab.id}`}
                    tabIndex={selected ? 0 : -1}
                    className={`tab${selected ? ' tab-active' : ''}`}
                    onClick={() => setActiveTab(tab.id)}
                    onKeyDown={(event) => handleTabKeyDown(event, index)}
                  >
                    <TabIcon className="tab-icon" size={15} strokeWidth={2} aria-hidden="true" />
                    <span>{tab.label}</span>
                    {tab.id === 'needs-human' && openHandoffs.length > 0 && (
                      <span
                        className={`tab-count${urgentOpen > 0 ? ' tab-count-urgent' : ''}`}
                      >
                        {openHandoffs.length}
                        {urgentOpen > 0 ? ` · ${urgentOpen} urgent` : ''}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>

            <div
              className="tab-panel"
              id={`panel-${activeTab}`}
              role="tabpanel"
              aria-labelledby={`tab-${activeTab}`}
              tabIndex={0}
            >
              <div className="tab-stage" key={activeTab}>
                {activeTab === 'schedule' && (
                  <ScheduleGrid
                    schedule={schedule}
                    status={scheduleStatus}
                    error={scheduleError}
                    onRetry={() => loadSchedule(run?.visit_date || visitDate)}
                  />
                )}
                {activeTab === 'needs-human' && (
                  <HandoffsTab
                    run={run}
                    schedule={schedule}
                    drafts={reviewDrafts}
                    onDraftChange={handleDraftChange}
                    onCommit={commitReview}
                    busy={busy === 'review'}
                    conflicts={reviewConflicts}
                  />
                )}
                {activeTab === 'log' && <LogTab run={run} />}
              </div>
            </div>
          </section>
        </main>

        <footer className="footer">
          <div className="footer-tags">
            <span className="footer-tag">
              <PhoneCall size={13} strokeWidth={1.9} aria-hidden="true" />
              Mock day · simulated calls only
            </span>
            <span className="footer-tag">
              <Database size={13} strokeWidth={1.9} aria-hidden="true" />
              PostgreSQL decides every booking · MongoDB keeps the evidence
            </span>
          </div>
          {inputPrompt && (
            <span className="footer-shortcut">
              <CornerDownLeft size={13} strokeWidth={2} aria-hidden="true" />
              Shortcut: press <kbd>1</kbd> <kbd>2</kbd> <kbd>3</kbd> to answer
            </span>
          )}
        </footer>
      </div>
    </>
  );
}
