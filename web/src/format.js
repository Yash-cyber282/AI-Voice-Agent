// Display labels shared by the panels. Every status has a text label so the UI
// never relies on colour alone.

export const SLOT_ORDER = ['10-12', '12-14', '14-16', '16-18'];

export const SLOT_LABELS = {
  '10-12': '10 am – 12 pm',
  '12-14': '12 pm – 2 pm',
  '14-16': '2 pm – 4 pm',
  '16-18': '4 pm – 6 pm',
};

export const SLOT_SHORT = {
  '10-12': '10–12',
  '12-14': '12–2',
  '14-16': '2–4',
  '16-18': '4–6',
};

export const APPLIANCE_LABELS = {
  washing_machine: 'Washing machine',
  refrigerator: 'Refrigerator',
  ceiling_fan: 'Ceiling fan',
  air_conditioner: 'Air conditioner',
  microwave_oven: 'Microwave oven',
  water_heater: 'Water heater',
  dishwasher: 'Dishwasher',
  air_cooler: 'Air cooler',
};

export const LANGUAGE_LABELS = {
  en: 'English',
  hi: 'Hindi',
  hinglish: 'Hinglish',
};

export const RUN_STATUS_LABELS = {
  awaiting_input: 'Awaiting customer input',
  awaiting_review: 'Awaiting dispatcher review',
  completed: 'Day committed',
  failed: 'Run failed',
};

export const VISIT_STATUS_LABELS = {
  pending: 'Pending',
  confirmed: 'Confirmed',
  cancelled: 'Cancelled',
  needs_human: 'Needs human',
  urgent: 'Urgent',
  do_not_call: 'Do not call',
  reschedule_pending: 'Reschedule pending',
  waiting: 'Waiting',
  declined: 'Declined',
};

export const STEP_LABELS = {
  menu: 'Main menu',
  offer_menu: 'Waiting-list offer',
  problem: 'Asking the problem',
  landmark: 'Asking the landmark',
  confirm_slot: 'Confirming the time slot',
  time_slot: 'Asking the preferred time',
  slot_offer: 'Offering an open slot',
  contradiction: 'Checking a contradiction',
  review: 'Dispatcher review',
};

const CALLING_STEPS = new Set(['menu', 'offer_menu']);
const DETAIL_STEPS = new Set([
  'problem',
  'landmark',
  'confirm_slot',
  'time_slot',
  'slot_offer',
  'contradiction',
]);

export function agentForPrompt(prompt) {
  if (!prompt) return null;
  if (prompt.kind === 'review') return 'Review & commit';
  if (CALLING_STEPS.has(prompt.step)) return 'Calling agent';
  if (DETAIL_STEPS.has(prompt.step)) return 'Detail agent';
  return 'Agent';
}

export function stepLabel(step) {
  return STEP_LABELS[step] || humanizeCode(step || '');
}

export function humanizeCode(code) {
  if (!code) return '';
  const text = String(code).replaceAll('_', ' ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function applianceLabel(code) {
  if (!code) return '';
  return APPLIANCE_LABELS[code] || humanizeCode(code);
}

export function visitStatusLabel(status) {
  return VISIT_STATUS_LABELS[status] || humanizeCode(status || '');
}

export function scheduleStatusLabel(status) {
  if (status === 'booked') return 'Booked';
  if (status === 'held') return 'Held';
  if (status === 'released') return 'Released';
  return 'Open';
}

export function formatTime(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function pad2(value) {
  return String(value).padStart(2, '0');
}

export function tomorrowIso() {
  const date = new Date();
  date.setDate(date.getDate() + 1);
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function isActiveStatus(status) {
  return status === 'awaiting_input' || status === 'awaiting_review';
}
