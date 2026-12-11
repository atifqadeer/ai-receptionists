import { useEffect, useState } from 'react';
import { API_BASE } from '../utils/agentApi';
import { useLocalStorage } from '../hooks/useLocalStorage';
import { DEFAULT_IDENTITY } from '../utils/agentDefaults';

// Settings > Agent > Agents Setup: the default agent (always there, used by
// Make Outbound Call, its name is the agent name everywhere) and more named
// AI agents for job calls (each with a daily call limit and calling hours),
// the live-agent extensions calls are transferred to, and the referral
// offer made to applicants who are not interested.
// Saved by the backend (app/services/outbound_agents.py).

interface Extension {
  id?: string; label: string; target: string; enabled: boolean;
  daily_limit: number; hours_start: string; hours_end: string; days: number[];
}
interface Agent {
  id?: string; name: string; enabled: boolean; daily_limit: number; busy_minutes: number; transfer_on_interest?: boolean;
  is_default?: boolean;
  company_hours?: boolean;   // true: calls whenever the company calling hours allow (no hours of its own)
  hours_start: string; hours_end: string; days: number[]; extensions: Extension[];
}
interface Referral { enabled: boolean; amount: number; queue_calls: boolean; message?: string }
interface Voicemail { enabled: boolean; message: string }
interface StatusExt { id: string; label: string; used: number; limit: number; unavailable: string }
interface StatusAgent { id: string; name: string; used: number; limit: number; unavailable: string; extensions: StatusExt[] }
interface View {
  agents: Agent[]; referral: Referral; voicemail?: Voicemail; status: StatusAgent[];
  defaults: { agent: Agent; extension: Extension };
  company_window?: { hours_start: string; hours_end: string; days: number[] };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/outbound-agents${path}`, { ...init, headers: { 'Content-Type': 'application/json' } });
  } catch {
    throw new Error(`Could not reach the backend at ${API_BASE}. Start it with start-app.bat.`);
  }
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch { /* not JSON */ }
    throw new Error(detail);
  }
  return res.json();
}

const DEFAULT_REFERRAL_MESSAGE = '{company} offers {amount} for every person you refer to us. Do you know anyone, a friend, family member or colleague, who might be looking for work?';
const DEFAULT_VOICEMAIL: Voicemail = { enabled: true, message: "Hello {name}, this is {agent} from {company}. Sorry we missed you. We'll try you again later, or you can call us back on this number. Thank you, goodbye." };
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const field = 'bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white focus:border-violet-500 outline-none';
const label = 'block text-xs text-gray-400 mb-1';

function Switch({ on, onChange, title }: { on: boolean; onChange: (v: boolean) => void; title?: string }) {
  return (
    <button type="button" aria-pressed={on} title={title} onClick={() => onChange(!on)}
      className={`relative w-11 h-6 rounded-full transition-all shrink-0 ${on ? 'bg-emerald-500' : 'bg-gray-700'}`}>
      <span className="absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white transition-transform" style={{ transform: on ? 'translateX(20px)' : 'none' }}></span>
    </button>
  );
}

function Hours({ value, onChange }: { value: { hours_start: string; hours_end: string; days: number[] }; onChange: (p: Partial<Agent & Extension>) => void }) {
  const toggle = (d: number) => onChange({ days: value.days.includes(d) ? value.days.filter((x) => x !== d) : [...value.days, d].sort() });
  return (
    <div className="flex flex-wrap items-center gap-2">
      <input type="time" value={value.hours_start} onChange={(e) => onChange({ hours_start: e.target.value })} className={field + ' w-32'} />
      <span className="text-gray-500 text-sm">to</span>
      <input type="time" value={value.hours_end} onChange={(e) => onChange({ hours_end: e.target.value })} className={field + ' w-32'} />
      <div className="flex gap-1">
        {DAYS.map((d, i) => (
          <button key={d} type="button" onClick={() => toggle(i)}
            className={`w-10 py-1.5 rounded-md text-xs font-medium border ${value.days.includes(i) ? 'bg-violet-600/30 border-violet-500 text-violet-100' : 'bg-gray-800 border-gray-700 text-gray-500'}`}>
            {d}
          </button>
        ))}
      </div>
    </div>
  );
}

const dayList = (days: number[]) => days.length === 7 ? 'every day'
  : days.join() === '0,1,2,3,4' ? 'Mon–Fri' : days.map((d) => DAYS[d]).join(', ');

// When this agent may call: the company calling hours (Settings › Calling ›
// Outbound Calling), or narrower hours of its own inside them.
function AgentHours({ agent, company, onChange }: {
  agent: Agent; company?: View['company_window']; onChange: (p: Partial<Agent>) => void;
}) {
  const own = !agent.company_hours;
  const companyText = company ? `${company.hours_start}–${company.hours_end}, ${dayList(company.days)}` : 'Settings › Calling › Outbound Calling';
  const outside = own && company && (agent.hours_start < company.hours_start || agent.hours_end > company.hours_end ||
    agent.days.some((d) => !company.days.includes(d)));
  return (
    <div className="rounded-lg border border-gray-700/60 bg-gray-900/40 p-3 space-y-2">
      <label className={label}>When this agent calls</label>
      <label className="flex items-start gap-2 text-sm text-gray-200 cursor-pointer">
        <input type="radio" checked={!own} onChange={() => onChange({ company_hours: true })} className="accent-violet-500 mt-1" />
        <span>Company calling hours <span className="text-gray-400">({companyText})</span>
          <span className="block text-xs text-gray-500">Recommended. Change them once in Settings › Calling › Outbound Calling and every agent follows.
            The Safe hours in the contact's local time (GuardRails › Call Rules) always apply as well.</span>
        </span>
      </label>
      <label className="flex items-start gap-2 text-sm text-gray-200 cursor-pointer">
        <input type="radio" checked={own} onChange={() => onChange({ company_hours: false })} className="accent-violet-500 mt-1" />
        <span>Fewer hours for this agent only
          <span className="block text-xs text-gray-500">e.g. mornings only. Job calls still never go out outside the company calling hours, whatever is set here.</span>
        </span>
      </label>
      {own && (
        <div className="pl-6 space-y-1">
          <Hours value={agent} onChange={onChange} />
          {outside && (
            <p className="text-xs text-amber-300"><i className="fa-solid fa-triangle-exclamation mr-1"></i>
              Part of these hours is outside the company calling hours ({companyText}): the agent won't call then.</p>
          )}
        </div>
      )}
    </div>
  );
}

function Usage({ used, limit, unavailable, what }: { used: number; limit: number; unavailable: string; what: string }) {
  const color = unavailable ? 'text-amber-300 bg-amber-500/10 border-amber-500/30' : 'text-emerald-300 bg-emerald-500/10 border-emerald-500/30';
  return (
    <span title={unavailable || 'Available now'} className={`text-xs px-2 py-1 rounded-md border whitespace-nowrap ${color}`}>
      <i className={`fa-solid ${unavailable ? 'fa-circle-pause' : 'fa-circle-check'} mr-1`}></i>
      Today: {used}{limit ? ` / ${limit}` : ''} {what}{unavailable ? ` · ${unavailable}` : ''}
    </span>
  );
}

// `part`: the Agents Setup, Referral Offer or Voicemail tab (all save the same record).
export default function OutboundAgents({ part = 'agents' }: { part?: 'agents' | 'referral' | 'voicemail' } = {}) {
  const [view, setView] = useState<View | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [referral, setReferral] = useState<Referral | null>(null);
  const [voicemail, setVoicemail] = useState<Voicemail>(DEFAULT_VOICEMAIL);
  const [open, setOpen] = useState<number | null>(0);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [saving, setSaving] = useState(false);
  // The default agent's name is the agent name used everywhere: keep the
  // copy in the Agent setup (sent with Save Configuration) in step.
  const [identity, setIdentity] = useLocalStorage('agent-identity', DEFAULT_IDENTITY);

  const apply = (v: View) => { setView(v); setAgents(v.agents); setReferral(v.referral); setVoicemail(v.voicemail ?? DEFAULT_VOICEMAIL); };
  useEffect(() => { request<View>('').then(apply).catch((e) => setError(e.message)); }, []);

  if (!view || !referral) {
    return <div className="text-sm text-gray-400">{error ? <span className="text-amber-300">{error}</span> : <><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</>}</div>;
  }

  const dirty = JSON.stringify({ agents, referral, voicemail }) !== JSON.stringify({ agents: view.agents, referral: view.referral, voicemail: view.voicemail ?? DEFAULT_VOICEMAIL });
  const setAgent = (i: number, patch: Partial<Agent>) => setAgents(agents.map((a, j) => (j === i ? { ...a, ...patch } : a)));
  const setExt = (i: number, k: number, patch: Partial<Extension>) =>
    setAgent(i, { extensions: agents[i].extensions.map((e, j) => (j === k ? { ...e, ...patch } : e)) });
  const addAgent = () => {
    setAgents([...agents, { ...view.defaults.agent, name: '', extensions: [] }]);
    setOpen(agents.length);
  };
  const removeAgent = (i: number) => {
    if (agents[i].is_default) return;
    if (!confirm(`Remove the agent "${agents[i].name || 'unnamed'}" and its extensions? (Saved when you press Save.)`)) return;
    setAgents(agents.filter((_, j) => j !== i));
    setOpen(null);
  };
  const addExt = (i: number) => setAgent(i, { extensions: [...agents[i].extensions, { ...view.defaults.extension }] });
  const removeExt = (i: number, k: number) => setAgent(i, { extensions: agents[i].extensions.filter((_, j) => j !== k) });
  const statusOf = (id?: string) => view.status.find((s) => s.id === id);

  const save = async () => {
    setSaving(true);
    try {
      const v = await request<View>('', { method: 'PUT', body: JSON.stringify({ agents, referral, voicemail }) });
      apply(v);
      const def = v.agents.find((a) => a.is_default);
      if (def && def.name !== identity.agentName) setIdentity({ ...identity, agentName: def.name });
      setError('');
      setNotice(part === 'referral' ? 'Saved. The next call uses this referral offer.'
        : part === 'voicemail' ? 'Saved. The next answering machine gets this message.' : 'Saved. The next call uses these agents.');
      setTimeout(() => setNotice(''), 3500);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-6">
      {part === 'agents' && (<>
      {/* ---- agents ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-4">
        <div className="flex flex-col md:flex-row md:items-start gap-3">
          <div className="flex-1">
            <h3 className="text-lg font-semibold text-white flex items-center gap-2">
              <i className="fa-solid fa-users text-violet-400"></i>Agents Setup
            </h3>
            <p className="text-sm text-gray-400 mt-1">
              The <strong className="text-gray-300">default agent</strong> makes calls on <strong className="text-gray-300">Make Outbound Call</strong>
              {' '}unless you pick another there, and its name is the agent name used everywhere (inbound calls, the website chat). It can't be removed.
              Give it one or more live-agent extensions to transfer calls to.
              With several agents, job calls are shared out: each call goes to the next agent in turn that is switched on, inside its
              calling hours and under its daily limit, and the applicant hears that agent's name. To use one agent only, choose it on
              <strong className="text-gray-300"> Outbound Job Calls</strong> or <strong className="text-gray-300">Make Outbound Call</strong>.
            </p>
          </div>
        </div>

        {agents.map((a, i) => {
          const st = statusOf(a.id);
          const expanded = open === i;
          return (
            <div key={a.id || `new-${i}`} className={`rounded-lg border ${a.enabled ? 'border-gray-700/60 bg-gray-800/30' : 'border-gray-800 bg-gray-900/40'}`}>
              <div className="flex flex-wrap items-center gap-3 p-4">
                <button onClick={() => setOpen(expanded ? null : i)} className="flex items-center gap-3 flex-1 min-w-0 text-left">
                  <div className={`w-9 h-9 rounded-full flex items-center justify-center font-semibold shrink-0 ${a.is_default ? 'bg-violet-500 text-white' : 'bg-violet-500/15 text-violet-300'}`}>
                    {(a.name || '?').charAt(0).toUpperCase()}
                  </div>
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-white truncate flex items-center gap-2">
                      {a.name || <span className="text-gray-500">Unnamed agent</span>}
                      {a.is_default && (
                        <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-violet-500/20 text-violet-200 border border-violet-500/40"
                          title="Used on Make Outbound Call unless you pick another; can't be removed">Default</span>
                      )}
                    </p>
                    <p className="text-xs text-gray-400">
                      {a.daily_limit ? `${a.daily_limit} calls a day` : 'No daily limit'} · {a.company_hours ? 'company calling hours' : `own hours ${a.hours_start}–${a.hours_end}`} ·{' '}
                      {a.extensions.length === 0 ? 'no live-agent transfer' : `${a.extensions.length} live-agent extension${a.extensions.length > 1 ? 's' : ''}`}
                    </p>
                  </div>
                  <i className={`fa-solid fa-chevron-${expanded ? 'up' : 'down'} text-gray-500 ml-auto`}></i>
                </button>
                {st && <Usage used={st.used} limit={st.limit} unavailable={st.unavailable} what="calls" />}
                {!a.is_default && <Switch on={a.enabled} onChange={(v) => setAgent(i, { enabled: v })} title="Agent on / off" />}
              </div>

              {expanded && (
                <div className="border-t border-gray-700/60 p-4 space-y-5">
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div>
                      <label className={label}>{a.is_default ? 'Name (the agent name used everywhere)' : 'Name the applicant hears'}</label>
                      <input value={a.name} maxLength={40} placeholder="e.g. Sarah" onChange={(e) => setAgent(i, { name: e.target.value })} className={field + ' w-full'} />
                    </div>
                    <div>
                      <label className={label}>Calls per day (0 = no limit)</label>
                      <input type="number" min={0} max={10000} value={a.daily_limit} onChange={(e) => setAgent(i, { daily_limit: Number(e.target.value) })} className={field + ' w-full'} />
                    </div>
                    <div>
                      <label className={label} title="The phone system doesn't tell us when a transferred call ends, so after a transfer the extension is counted as busy for this long and the next transfer goes to another one.">
                        After a transfer, treat the extension as busy for (minutes, 0 = no)
                      </label>
                      <input type="number" min={0} max={240} value={a.busy_minutes ?? 0} onChange={(e) => setAgent(i, { busy_minutes: Number(e.target.value) })} className={field + ' w-full'} />
                    </div>
                  </div>
                  <AgentHours agent={a} company={view.company_window} onChange={(p) => setAgent(i, p)} />

                  {/* extensions */}
                  <div className="space-y-3">
                    <div className="flex items-center gap-3">
                      <div className="flex-1">
                        <p className="text-sm font-medium text-white"><i className="fa-solid fa-headset text-violet-300 mr-2"></i>Live-agent transfer</p>
                        <p className="text-xs text-gray-400 mt-0.5">
                          When the applicant is interested, the call is transferred to one of these extensions (or phone numbers).
                          One extension: always that one. Several: taken in turn, skipping any that are off, outside office hours, at their limit or busy.
                          If the phone system reports an extension busy or unanswered, the call moves straight on to the next one
                          (and that extension is skipped for 3 minutes). All busy: the agent offers the applicant a callback and asks
                          when suits them; the callback goes on the Follow-ups page. On Make Outbound Call, the same happens when the
                          person asks to speak to someone.
                        </p>
                      </div>
                      <button onClick={() => addExt(i)} className="px-3 py-1.5 rounded-lg border border-violet-500/50 text-violet-200 hover:bg-violet-500/10 text-sm shrink-0">
                        <i className="fa-solid fa-plus mr-1.5"></i>Add extension
                      </button>
                    </div>
                    <label className="flex items-start gap-3 text-sm text-gray-300 rounded-lg border border-gray-700/60 bg-gray-900/40 p-3">
                      <Switch on={a.transfer_on_interest ?? true} onChange={(v) => setAgent(i, { transfer_on_interest: v })} />
                      <span>
                        Transfer interested people on <strong className="text-gray-100">Make Outbound Call</strong> too
                        <span className="block text-xs text-gray-400 mt-0.5">
                          When this agent is chosen on the dial pad and the person says they're interested (e.g. “yes, I'm looking”),
                          {' '}{a.name || 'the agent'} says “Let me put you through to one of my colleagues” and transfers them to these extensions.
                          Off: they're only put through if they ask for a person, or you press Transfer.
                        </span>
                      </span>
                    </label>
                    {a.extensions.length === 0 && (
                      <p className="text-xs text-gray-500 border border-dashed border-gray-700 rounded-lg p-3">
                        No extensions: interested applicants are told a recruiter will contact them (no transfer).
                      </p>
                    )}
                    {a.extensions.map((e, k) => {
                      const es = st?.extensions.find((x) => x.id === e.id);
                      return (
                        <div key={e.id || `new-${k}`} className={`rounded-lg border p-3 space-y-3 ${e.enabled ? 'border-gray-700 bg-gray-900/50' : 'border-gray-800 bg-gray-900/30 opacity-70'}`}>
                          <div className="grid grid-cols-1 md:grid-cols-[1fr_1fr_140px_auto] gap-3 items-end">
                            <div>
                              <label className={label}>Live agent's name</label>
                              <input value={e.label} placeholder="e.g. Ali – Sales" maxLength={60} onChange={(ev) => setExt(i, k, { label: ev.target.value })} className={field + ' w-full'} />
                            </div>
                            <div>
                              <label className={label}>Extension or phone number</label>
                              <input value={e.target} placeholder="e.g. 201 or 07700 900123" onChange={(ev) => setExt(i, k, { target: ev.target.value })} className={field + ' w-full'} />
                            </div>
                            <div>
                              <label className={label}>Transfers per day</label>
                              <input type="number" min={0} max={10000} value={e.daily_limit} onChange={(ev) => setExt(i, k, { daily_limit: Number(ev.target.value) })} className={field + ' w-full'} />
                            </div>
                            <div className="flex items-center gap-2 pb-1">
                              <Switch on={e.enabled} onChange={(v) => setExt(i, k, { enabled: v })} title="Extension on / off" />
                              <button onClick={() => removeExt(i, k)} title="Remove extension" className="w-9 h-9 rounded-lg text-gray-400 hover:text-red-300 hover:bg-red-500/10">
                                <i className="fa-solid fa-trash"></i>
                              </button>
                            </div>
                          </div>
                          <div className="flex flex-wrap items-center gap-3">
                            <span className="text-xs text-gray-400">Office hours:</span>
                            <Hours value={e} onChange={(p) => setExt(i, k, p)} />
                            {es && <Usage used={es.used} limit={es.limit} unavailable={es.unavailable} what="transfers" />}
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  <div className="flex justify-end">
                    {a.is_default ? (
                      <span className="text-xs text-gray-500"><i className="fa-solid fa-lock mr-1.5"></i>The default agent can't be removed or switched off.</span>
                    ) : (
                      <button onClick={() => removeAgent(i)} className="text-sm text-red-300 hover:text-red-200">
                        <i className="fa-solid fa-trash mr-1.5"></i>Remove this agent
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          );
        })}

        <button onClick={addAgent}
          className="w-full py-3 rounded-lg border border-dashed border-violet-500/50 text-violet-200 hover:bg-violet-500/10 text-sm font-medium">
          <i className="fa-solid fa-plus mr-2"></i>Add agent
        </button>
      </div>

      </>)}

      {part === 'referral' && (<>
      {/* ---- referral offer ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-4">
        <div className="flex items-start gap-3">
          <div className="flex-1">
            <h3 className="text-lg font-semibold text-white flex items-center gap-2">
              <i className="fa-solid fa-gift text-violet-400"></i>Referral offer
            </h3>
            <p className="text-sm text-gray-400 mt-1">
              When an applicant is not interested, the agent offers a reward for referring someone, and asks for that person's name and phone number.
              Referrals are listed on the <strong className="text-gray-300">Referrals</strong> page. All agents offer the same amount.
            </p>
          </div>
          <Switch on={referral.enabled} onChange={(v) => setReferral({ ...referral, enabled: v })} />
        </div>
        {referral.enabled && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-3">
              <label className="text-sm text-gray-300">Reward per referral</label>
              <div className="flex items-center">
                <span className="px-3 py-2 bg-gray-700 border border-gray-700 rounded-l-lg text-sm text-gray-200">£</span>
                <input type="number" min={0} step="0.01" value={referral.amount}
                  onChange={(e) => setReferral({ ...referral, amount: Number(e.target.value) })} className={field + ' w-28 rounded-l-none'} />
              </div>
            </div>
            <label className="flex items-center gap-3 text-sm text-gray-300">
              <Switch on={referral.queue_calls} onChange={(v) => setReferral({ ...referral, queue_calls: v })} />
              Add the referred person to Job Calls for the same job (Do Not Call and Call Rules still apply)
            </label>
            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="text-sm text-gray-300">What the agent says</label>
                {view.referral.message !== DEFAULT_REFERRAL_MESSAGE && (
                  <button type="button" onClick={() => setReferral({ ...referral, message: DEFAULT_REFERRAL_MESSAGE })}
                    className="text-xs text-violet-300 hover:text-violet-200">Reset to the standard wording</button>
                )}
              </div>
              <textarea rows={3} maxLength={600} value={referral.message ?? DEFAULT_REFERRAL_MESSAGE}
                onChange={(e) => setReferral({ ...referral, message: e.target.value })} className={field + ' w-full resize-y'} />
              <p className="text-xs text-gray-500 mt-1">
                {'{company}'} = {identity.companyName || 'your company'}, {'{amount}'} = the reward above. End with a yes/no question,
                then the agent asks for the person's name and phone number.
              </p>
            </div>
            <div className="text-xs text-gray-400 bg-gray-800/40 border border-gray-700/60 rounded-lg p-3">
              <i className="fa-solid fa-quote-left text-violet-300 mr-1.5"></i>
              The agent says: “No problem at all, thank you for letting me know. Before you go,{' '}
              {(referral.message?.trim() || DEFAULT_REFERRAL_MESSAGE)
                .replace(/\{company\}/g, identity.companyName || 'your company')
                .replace(/\{amount\}/g, `£${Number.isInteger(referral.amount) ? referral.amount : (referral.amount || 0).toFixed(2)}`)}”
            </div>
          </div>
        )}
      </div>

      </>)}

      {part === 'voicemail' && (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-4">
          <div className="flex items-start gap-3">
            <div className="flex-1">
              <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                <i className="fa-solid fa-voicemail text-violet-400"></i>Voicemail
              </h3>
              <p className="text-sm text-gray-400 mt-1">
                When an answering machine picks up (Make Outbound Call, callbacks and Outbound Job Calls), the agent waits for the
                beep, leaves this message and hangs up. The number is tried again later (Settings › GuardRails sets when).
                Switched off, the agent hangs up without leaving a message.
              </p>
            </div>
            <Switch on={voicemail.enabled} onChange={(v) => setVoicemail({ ...voicemail, enabled: v })} />
          </div>
          {voicemail.enabled && (
            <div className="space-y-3">
              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="text-sm text-gray-300">The message</label>
                  {voicemail.message !== DEFAULT_VOICEMAIL.message && (
                    <button type="button" onClick={() => setVoicemail({ ...voicemail, message: DEFAULT_VOICEMAIL.message })}
                      className="text-xs text-violet-300 hover:text-violet-200">Reset to the standard wording</button>
                  )}
                </div>
                <textarea rows={3} maxLength={600} value={voicemail.message}
                  onChange={(e) => setVoicemail({ ...voicemail, message: e.target.value })} className={field + ' w-full resize-y'} />
                <p className="text-xs text-gray-500 mt-1">
                  {'{name}'} = their first name, {'{agent}'} = the agent making the call, {'{company}'} = {identity.companyName || 'your company'},
                  {' '}{'{job}'} = the job title (job calls).
                </p>
              </div>
              <div className="text-xs text-gray-400 bg-gray-800/40 border border-gray-700/60 rounded-lg p-3">
                <i className="fa-solid fa-quote-left text-violet-300 mr-1.5"></i>
                The agent leaves: “{(voicemail.message.trim() || DEFAULT_VOICEMAIL.message)
                  .replace(/\{name\}/g, 'Sarah').replace(/\{agent\}/g, agents.find((a) => a.is_default)?.name || identity.agentName || 'Daniel')
                  .replace(/\{company\}/g, identity.companyName || 'your company').replace(/\{job\}/g, 'Care Assistant')}”
              </div>
            </div>
          )}
        </div>
      )}

      {error && <p className="text-sm text-red-300"><i className="fa-solid fa-circle-xmark mr-1.5"></i>{error}</p>}
      {notice && <p className="text-sm text-emerald-300"><i className="fa-solid fa-circle-check mr-1.5"></i>{notice}</p>}
      <div className="flex justify-end gap-3">
        <button onClick={() => apply(view)} disabled={!dirty} className="px-4 py-2.5 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-50">
          Undo changes
        </button>
        <button onClick={save} disabled={saving || !dirty}
          className="px-5 py-2.5 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'} mr-2`}></i>{part === 'referral' ? 'Save referral offer' : part === 'voicemail' ? 'Save voicemail' : 'Save agents'}
        </button>
      </div>
    </div>
  );
}
