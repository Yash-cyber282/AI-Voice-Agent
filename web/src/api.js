// Thin client for the /api routes. Every failure becomes an ApiError so the
// UI can show the server's shared {code, message, details} body consistently.

const API_BASE = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '');

export class ApiError extends Error {
  constructor({ status, code, message, details }) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request(path, { method = 'GET', body } = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: 'Could not reach the server. Check that the API is running, then try again.',
    });
  }

  const raw = await response.text();
  let data = null;
  if (raw) {
    try {
      data = JSON.parse(raw);
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    const errorBody = data && typeof data === 'object' ? data : {};
    throw new ApiError({
      status: response.status,
      code: errorBody.code || `HTTP_${response.status}`,
      message: errorBody.message || `The request failed with status ${response.status}.`,
      details: errorBody.details,
    });
  }

  if (data === null) {
    throw new ApiError({
      status: response.status,
      code: 'BAD_RESPONSE',
      message: 'The server returned an empty or unreadable response.',
    });
  }
  return data;
}

function runPath(runId, suffix = '') {
  return `/api/runs/${encodeURIComponent(runId)}${suffix}`;
}

export function startRun(visitDate) {
  const body = visitDate ? { visit_date: visitDate } : {};
  return request('/api/runs', { method: 'POST', body });
}

export function getRun(runId) {
  return request(runPath(runId));
}

export function submitInput(runId, payload) {
  return request(runPath(runId, '/input'), { method: 'POST', body: payload });
}

export function submitReview(runId, actions) {
  return request(runPath(runId, '/review'), { method: 'POST', body: { actions } });
}

export function getSchedule(visitDate) {
  return request(`/api/schedule?date=${encodeURIComponent(visitDate)}`);
}

export function getEscalations(visitDate) {
  return request(`/api/escalations?date=${encodeURIComponent(visitDate)}`);
}
