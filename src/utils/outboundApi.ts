// Client for VoIP settings and outbound job calls (python-backend:
// /api/telephony and /api/outbound).
import { API_BASE } from './agentApi';
import { withToken } from './auth';

export interface ProviderField {
  key: string;
  label: string;
  placeholder?: string;
  secret?: boolean;
  multiline?: boolean;
  optional?: boolean;
}

export interface TelephonySettings {
  provider: string;
  credentials: Record<string, Record<string, string>>;
  from_number: string;
  public_url: string;
  default_country_code: string;
  call_mode: 'auto' | 'manual';
  calling_hours_start: string;
  calling_hours_end: string;
  calling_days: number[];
  timezone: string;
  max_concurrent_calls: number;
  max_attempts: number;
  retry_minutes: number;
  language: string;
  voice: string;
  result_webhook_url: string;
  crm_api_url: string;
  crm_api_key: string;
  crm_result_key?: string;
  crm_poll_minutes: number;
  crm_id_field?: string;
  sip_domain: string;
  inbound: InboundSettings;
  providers: Record<string, { name: string; fields: ProviderField[] }>;
  configured: boolean;
  missing: string[];
  within_calling_hours?: boolean;
}

/** Incoming calls: the agent registers this extension and answers it. */
export interface InboundSettings {
  enabled: boolean;
  extension: string;
  password: string;
  server: string;
  port: string;
  local_port: string;
  greeting: string;
  max_concurrent: number;
}

export interface InboundStatus {
  state: 'disabled' | 'registered' | 'error';
  message: string;
  enabled: boolean;
  extension: string;
  active_calls: number;
}

export interface InboundCall {
  id: string;
  caller_number: string;
  caller_name: string;
  extension: string;
  // also dnc / not_interested / wrong_number / callback / voicemail (see utils/callStatus.ts)
  status: string;
  direction?: 'inbound' | 'outbound';
  /** 'browser': a "Test in browser" call from Make Outbound Call (no phone line, no recording). */
  channel?: 'browser';
  /** A dial-pad call made with a lead campaign's script (stored with the job calls). */
  lead_campaign_id?: string | null;
  outcome?: string;
  outcome_said?: string;
  callback_when?: string;
  reason?: string;
  started_at: string;
  answered_at: string | null;
  ended_at: string | null;
  ended_by?: 'agent' | 'caller';
  error: string | null;
  /** 'system': what happened on the line (a transfer attempt, an answering machine), not words said. */
  transcript: Array<{ role: 'agent' | 'caller' | 'system'; text: string; interrupted?: boolean; unclear?: boolean; voicemail?: boolean }>;
  /** Make Outbound Call: the Outbound Agent making the call (none: Agent Setup's name). */
  agent_id?: string | null;
  agent_name?: string | null;
  /** Live-agent transfer: put through, a callback when all were busy, or why it couldn't. */
  transfer?: TransferRecord | null;
  voicemail?: VoicemailRecord | null;
  /** A message the caller left for the team. */
  message?: string;
}

/** One extension rung during a live-agent transfer. */
export interface TransferAttempt {
  to: string;
  target: string;
  at: string;
  result: 'answered' | 'busy' | 'no_answer' | 'declined' | 'caller_hung_up' | 'failed';
  code?: number;
  reason?: string;
}

/** A live-agent transfer on a call: who was rung, why each failed, and whether the AI agent took the caller back. */
export interface TransferRecord {
  status: 'transferring' | 'requested' | 'transferred' | 'callback' | 'callback_declined' | 'message' | 'failed';
  label?: string;
  target?: string;
  when?: string;
  reason?: string;
  at?: string;
  from_agent?: string;
  started_at?: string;
  attempts?: TransferAttempt[];
  resumed_by_ai?: boolean;
  failure_reason?: string;
  caller_hung_up?: boolean;
  outcome?: string;
  message?: string;
}

/** An answering machine on the call: how it was recognised and whether the message was left. */
export interface VoicemailRecord {
  detected: boolean;
  detected_by?: string;
  at?: string;
  left: boolean;
  completed?: boolean;
  message?: string;
  recording_started_by?: string;
  skipped?: string;
  note?: string;
}

/** An earlier call with the same number (GET /api/telephony/history). */
export interface PreviousCall {
  id: string;
  source: 'inbound' | 'dial pad' | 'job call' | 'lead call';
  direction: 'inbound' | 'outbound';
  number: string;
  name: string;
  agent_name: string;
  job_title?: string;
  started_at: string | null;
  answered_at: string | null;
  ended_at: string | null;
  duration: number;
  status: string;
  outcome: string;
  transfer: TransferRecord | null;
  voicemail: VoicemailRecord | null;
  message: string;
  summary: string;
  transcript: Array<{ role: 'agent' | 'caller' | 'system'; text: string; interrupted?: boolean }>;
  notes: Array<{ at: string; kind: string; text: string }>;
}

export interface InboundStats {
  total: number;
  today: number;
  completed: number;
  failed: number;
  live: number;
  avg_seconds: number;
  unique_callers: number;
}

/** A moment in a call's event log (data/call_audit/.../events.jsonl). */
export interface CallEvent {
  t: number;
  event: string;
  [key: string]: any;
}

export interface InboundCallDetail extends InboundCall {
  events: CallEvent[];
  has_recording: boolean;
}

/** One applicant response during a call, saved by the agent. */
export interface CallNote {
  at: string;
  kind: 'question' | 'unanswered' | 'off_topic' | 'decision' | 'response' | 'silence' | 'unclear' | 'screening' | 'meeting' | 'referral';
  applicant: string;
  agent: string;
  interrupted: boolean;
}

// ---- Screening questions (Settings > Agent > Scripts) ----

export type ScreeningRule = 'yes' | 'no' | 'min' | 'note';

export interface ScreeningQuestion {
  id: string;
  label: string;        // short name, e.g. "NMC PIN"
  ask: string;          // what the agent says
  rule: ScreeningRule;  // yes/no/min: must pass; note: just recorded
  need: string;         // what the role needs (said when they fail), e.g. "an active NMC PIN"
  min: number;          // for rule "min": the lowest number that passes
  enabled: boolean;
}

export interface ScreeningRole {
  id: string;
  name: string;         // e.g. "Nurse"
  enabled: boolean;
  match: string;        // words in the job title that pick this role, comma separated
  questions: ScreeningQuestion[];
}

export interface ScreeningSetup { enabled: boolean; roles: ScreeningRole[] }

export interface ScreeningAnswer {
  id: string; label: string; question: string; answer: string; value: string | number;
  rule: ScreeningRule; result: 'pass' | 'fail' | 'review' | 'noted';
}

export interface ScreeningProgress {
  role: string;
  answers: ScreeningAnswer[];
  verdict: 'passed' | 'failed' | 'review' | null;
  started?: boolean;
}

export type Campaign = 'applicants' | 'leads';

export interface OutboundCall {
  id: string;
  campaign?: Campaign;  // leads: the headhunting script (Settings › Agent › Lead Generation)
  lead_campaign_id?: string | null;  // which lead campaign
  source: string;
  batch?: string;
  applicant: { applicant_id?: string; first_name?: string; last_name?: string; phone: string; email?: string; postcode?: string };
  job: Record<string, string>;
  status: string;
  outcome: string | null;
  callback_when?: string;
  send_details?: boolean;
  /** The Outbound Agent chosen for this call (none: the agents take turns). */
  assigned_agent_id?: string | null;
  /** The Outbound Agent that made the last attempt. */
  agent_name?: string | null;
  answered_at?: string | null;
  held_reason?: string | null;
  /** Live-agent transfer: put through, or a callback when every extension was busy. */
  transfer?: TransferRecord | null;
  voicemail?: VoicemailRecord | null;
  attempts: number;
  next_attempt_at: string | null;
  error: string | null;
  transcript: Array<{ role: 'agent' | 'applicant' | 'system'; text: string; interrupted?: boolean; voicemail?: boolean }>;
  notes?: CallNote[];
  /** The conversation's progress; `screening` holds the screening answers. */
  state?: { screening?: ScreeningProgress } & Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface CallsResponse {
  calls: OutboundCall[];
  call_mode: 'auto' | 'manual';
  configured: boolean;
  missing: string[];
  within_calling_hours: boolean;
}

// A backend that accepts the connection but never answers (frozen or
// paused) would otherwise leave pages on "Loading…" forever.
const TIMEOUT_MS = 20000;

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      signal: ctl.signal,
      headers: init.body instanceof FormData ? init.headers : { 'Content-Type': 'application/json', ...(init.headers || {}) },
    });
  } catch (e: any) {
    throw new Error(e?.name === 'AbortError'
      ? `The backend at ${API_BASE} is not responding (no answer in ${TIMEOUT_MS / 1000}s). Restart it with start-app.bat.`
      : `Could not reach the backend at ${API_BASE}. Start it with start-app.bat.`);
  } finally {
    clearTimeout(timer);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as any)?.detail || `Request failed (${res.status})`);
  return data as T;
}

/** An Outbound Agent to choose on Outbound Job Calls and the dial pad. */
export interface AgentChoice {
  id: string;
  name: string;
  /** The default agent (Settings › Agent › Agents Setup): always there. */
  is_default?: boolean;
  /** Why it can't call now ("" = it can). */
  unavailable: string;
  extensions: number;
  free_extensions: number;
  extension_list: Array<{ id: string; label: string; target: string; unavailable: string }>;
}

export const agentsApi = {
  choices: () => call<{ agents: AgentChoice[] }>('/api/outbound-agents/choices'),
};

export const telephonyApi = {
  get: () => call<TelephonySettings>('/api/telephony/settings'),
  save: (s: Partial<TelephonySettings>) => call<TelephonySettings>('/api/telephony/settings', { method: 'PUT', body: JSON.stringify(s) }),
  test: () => call<{ ok: boolean; message: string }>('/api/telephony/test', { method: 'POST' }),
  inbound: () => call<{ status: InboundStatus; calls: InboundCall[]; stats: InboundStats }>('/api/telephony/inbound'),
  clearInbound: () => call('/api/telephony/inbound/calls', { method: 'DELETE' }),
  inboundCall: (id: string) => call<InboundCallDetail>(`/api/telephony/inbound/calls/${id}`),
  deleteInboundCall: (id: string) => call(`/api/telephony/inbound/calls/${id}`, { method: 'DELETE' }),
  inboundRecordingUrl: (id: string) => withToken(`${API_BASE}/api/telephony/inbound/calls/${id}/recording`),
  // Make Outbound Call dial pad: the agent phones a number over the SIP Account.
  dialed: () => call<{ calls: InboundCall[] }>('/api/telephony/dialed'),
  /** Earlier calls with this number (all call logs), newest first; `exclude`: the live call. */
  history: (number: string, exclude = '') =>
    call<{ number: string; calls: PreviousCall[] }>(`/api/telephony/history?number=${encodeURIComponent(number)}&exclude=${encodeURIComponent(exclude)}`),
  dial: (number: string, name = '', opening = '', agentId = '') => call<{ id: string }>('/api/telephony/dial', { method: 'POST', body: JSON.stringify({ number, name, opening, agent_id: agentId }) }),
  /** Dial pad with a lead campaign's script: queued as a lead of that campaign and dialled at once. */
  dialLead: (number: string, name: string, postcode: string, leadCampaignId: string, agentId = '') =>
    call<OutboundCall>('/api/telephony/dial-lead', { method: 'POST', body: JSON.stringify({ number, name, postcode, lead_campaign_id: leadCampaignId, agent_id: agentId }) }),
  dialOpening: () => call<{ opening: string }>('/api/telephony/dial/opening'),
  hangup: (id: string) => call(`/api/telephony/dialed/${id}/hangup`, { method: 'POST' }),
  /** Put a live dial-pad call through to a live agent: an extension id, a typed extension/number, or {} for the next free one. */
  transfer: (id: string, to: { ext_id?: string; target?: string }) =>
    call<{ ok: boolean; to: string }>(`/api/telephony/dialed/${id}/transfer`, { method: 'POST', body: JSON.stringify(to) }),
  clearDialed: () => call('/api/telephony/dialed', { method: 'DELETE' }),
  /** A finished "Test in browser" call, saved to the call log with the dial-pad calls. keepalive: it still goes out while the page closes. */
  logBrowserCall: (c: { number: string; name: string; agent_name: string; started_at: string; ended_at: string; transcript: Array<{ role: 'agent' | 'caller'; text: string }> }) =>
    call<{ id: string }>('/api/telephony/dialed/browser', { method: 'POST', body: JSON.stringify(c), keepalive: true }),
};

export interface CrmPull {
  at: string;
  url: string;
  fetched?: number;
  added?: number;
  already_imported?: number;
  already_called?: number;
  ids?: string[];
  rejected?: Array<{ row: number; reason: string; name: string }>;
  /** Contacts not queued on this refresh, and why. */
  skipped?: CrmSkipped[];
  error?: string;
}

export interface CrmSkipped {
  reason: 'already here' | 'already called' | string;
  name: string;
  applicant_id?: string | null;
  job_id?: string | null;
  job_title?: string | null;
  phone?: string | null;
  /** When the agent last called them (already called only). */
  at?: string;
}

export interface CrmResultsStatus {
  url: string;
  sent: number;
  unsent: number;
  last: { at: string; call_id: string; ok: boolean; error: string | null; status: string; outcome: string | null; name: string } | null;
}
export interface CrmStatus { last: CrmPull | null; imported_total: number; results: CrmResultsStatus }

export interface DncEntry {
  number: string;
  name: string;
  added_at: string;
  source: string;
  said: string;
  call_id: string;
}

export const dncApi = {
  list: () => call<{ numbers: DncEntry[] }>('/api/outbound/dnc'),
  add: (number: string, name = '') => call<DncEntry>('/api/outbound/dnc', { method: 'POST', body: JSON.stringify({ number, name }) }),
  remove: (number: string) => call(`/api/outbound/dnc/${encodeURIComponent(number)}`, { method: 'DELETE' }),
};

export interface NotInterestedEntry {
  number: string;
  name: string;
  /** Last time they said it. */
  at: string;
  first_at: string;
  times: number;
  source: string;
  said?: string;
  job?: string;
  call_id: string;
  /** While Call Rules still holds the number (not called until then). */
  held_until: string | null;
  on_dnc: boolean;
}

export interface HungUpCall {
  call_id: string;
  /** 'job call' | 'dial pad' | 'inbound call' | 'call' (call no longer in the history) */
  kind: string;
  number: string;
  name: string;
  job: string;
  /** What they had decided before hanging up (e.g. interested). */
  outcome: string;
  at: string;
  talk_seconds: number | null;
  agent_last: string;
  contact_last: string;
  turns: number;
  held_until: string | null;
  on_dnc: boolean;
}

export const hungUpApi = {
  list: () => call<{ calls: HungUpCall[] }>('/api/outbound/hung-up'),
  release: (number: string) => call(`/api/outbound/hung-up/${encodeURIComponent(number)}/release`, { method: 'POST' }),
};

export const notInterestedApi = {
  list: () => call<{ numbers: NotInterestedEntry[] }>('/api/outbound/not-interested'),
  remove: (number: string) => call(`/api/outbound/not-interested/${encodeURIComponent(number)}`, { method: 'DELETE' }),
  toDnc: (number: string) => call(`/api/outbound/not-interested/${encodeURIComponent(number)}/dnc`, { method: 'POST' }),
};

/** A callback or meeting request from chat or a call (python-backend app/services/follow_ups.py). */
export interface FollowUp {
  id: string;
  kind: 'callback' | 'meeting';
  source: string;              // chat / job call / dial pad / inbound call
  name: string;
  phone: string;
  email: string;
  when: string;                // the time they asked for, as they said it
  due_at: string | null;
  said: string;
  ref: string;                 // the call or chat it came from
  job: string;
  auto_dial: boolean;          // the agent dials it again itself
  round: number;
  status: 'open' | 'scheduled' | 'dialled' | 'done' | 'failed' | 'cancelled';
  note: string;
  result: string;
  created_at: string;
  updated_at: string;
}

export const followUpsApi = {
  list: () => call<{ items: FollowUp[] }>('/api/outbound/follow-ups'),
  update: (id: string, changes: Partial<Pick<FollowUp, 'status' | 'auto_dial' | 'note'>>) =>
    call<FollowUp>(`/api/outbound/follow-ups/${id}`, { method: 'PATCH', body: JSON.stringify(changes) }),
  remove: (id: string) => call(`/api/outbound/follow-ups/${id}`, { method: 'DELETE' }),
};

export const outboundApi = {
  crmPull: () => call<CrmPull>('/api/outbound/crm/pull', { method: 'POST' }),
  crmStatus: () => call<CrmStatus>('/api/outbound/crm/status'),
  crmResend: () => call<{ tried: number; sent: number; failed: number; status: CrmStatus }>('/api/outbound/crm/resend', { method: 'POST' }),
  list: () => call<CallsResponse>('/api/outbound/calls'),
  /** campaign: for rows without a Campaign column ('applicants' or 'leads');
   *  leadCampaignId: the lead campaign those leads go into. */
  uploadCsv: (file: File, campaign: Campaign = 'applicants', leadCampaignId = '') => {
    const form = new FormData();
    form.append('file', file);
    return call<{ added: number; skipped: any[]; rejected: Array<{ row: number; reason: string; name: string }> }>(
      `/api/outbound/upload-csv?campaign=${campaign}&lead_campaign=${encodeURIComponent(leadCampaignId)}`, { method: 'POST', body: form });
  },
  /** agentId: the Outbound Agent to make the call; '' = the agents take turns. */
  dial: (id: string, agentId = '') => call<OutboundCall>(`/api/outbound/calls/${id}/dial`, { method: 'POST', body: JSON.stringify({ agent_id: agentId }) }),
  getCall: (id: string) => call<OutboundCall>(`/api/outbound/calls/${id}`),
  hangupCall: (id: string) => call<{ ok: boolean }>(`/api/outbound/calls/${id}/hangup`, { method: 'POST' }),
  dialAll: (agentId = '') => call<{ requested: number }>('/api/outbound/dial-all', { method: 'POST', body: JSON.stringify({ agent_id: agentId }) }),
  cancel: (id: string) => call<OutboundCall>(`/api/outbound/calls/${id}/cancel`, { method: 'POST' }),
  remove: (id: string) => call(`/api/outbound/calls/${id}`, { method: 'DELETE' }),
  removeMany: (ids: string[]) => call<{ removed: number; kept_in_progress: number }>('/api/outbound/calls/delete', { method: 'POST', body: JSON.stringify({ ids }) }),
  preview: (id: string, body: { reset?: boolean; message?: string }) =>
    call<{ reply: string; ended: boolean; outcome: string | null }>(`/api/outbound/calls/${id}/preview`, { method: 'POST', body: JSON.stringify(body) }),
  get templateUrl() { return withToken(`${API_BASE}/api/outbound/template.csv`); },
};

// Screening questions per role (python-backend app/services/screening.py).
export const screeningApi = {
  get: () => call<ScreeningSetup>('/api/screening'),
  save: (s: ScreeningSetup) => call<ScreeningSetup>('/api/screening', { method: 'PUT', body: JSON.stringify(s) }),
  /** How the agent would read `answer` for a question with this rule. */
  check: (rule: ScreeningRule, min: number, answer: string) =>
    call<{ value: string | number; result: 'pass' | 'fail' | 'noted' | 'unclear' }>(
      '/api/screening/check', { method: 'POST', body: JSON.stringify({ rule, min, answer }) }),
};

// ---- Response scripts (Settings > Agent > Scripts): interested / not interested / objections ----

export interface ObjectionScript {
  id: string;
  label: string;     // e.g. "Pay too low"
  match: string;     // phrases that mean this objection, comma separated
  reply: string;     // the rebuttal the agent gives
  enabled: boolean;
}

export interface ResponseScripts {
  interested: string;
  not_interested: string;
  unsure: string;
  objections: ObjectionScript[];
}

export const responseScriptsApi = {
  get: () => call<ResponseScripts>('/api/screening/responses'),
  save: (s: ResponseScripts) => call<ResponseScripts>('/api/screening/responses', { method: 'PUT', body: JSON.stringify(s) }),
  /** The objection script a sentence would trigger, if any. */
  check: (text: string) =>
    call<{ objection: ObjectionScript | null }>('/api/screening/responses/check', { method: 'POST', body: JSON.stringify({ text }) }),
};

// ---- Lead Generation (Settings › Agent › Lead Generation): the headhunting call script ----

export interface LeadQuestion {
  id: string; label: string; ask: string;
  rule: ScreeningRule; need: string; min: number; enabled: boolean;
  on_fail: 'end' | 'follow_up';   // follow_up: not a fail, a recruiter checks (e.g. sponsorship)
  fail_line: string;               // what the agent says when the answer doesn't meet the rule
}

export interface LeadCampaign {
  id: string;           // '' until first saved
  name: string;
  enabled: boolean;     // off: its queued calls are not dialled
  role: string;
  opening: string;
  not_interested_retry: string;
  not_interested_final: string;
  not_interested_dnc: boolean;
  no_nursing_homes_match: string;
  no_nursing_homes_ask: string;
  bad_experience_reply: string;
  no_nursing_homes_final: string;
  before_questions: string;
  questions: LeadQuestion[];
  transfer_line: string;
  no_transfer_line: string;
}

export interface LeadCampaigns {
  campaigns: LeadCampaign[];
  template: LeadCampaign;   // the default script, for a new campaign
}

export const leadCampaignApi = {
  get: () => call<LeadCampaigns>('/api/screening/leads'),
  save: (campaigns: LeadCampaign[]) => call<LeadCampaigns>('/api/screening/leads', { method: 'PUT', body: JSON.stringify({ campaigns }) }),
  setEnabled: (id: string, enabled: boolean) =>
    call<LeadCampaigns>(`/api/screening/leads/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ enabled }) }),
};
