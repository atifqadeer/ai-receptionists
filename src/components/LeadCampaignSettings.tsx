// Settings > Agent > Scripts > Leads campaign: the headhunting call script for
// people who haven't applied (contacts uploaded as "Leads"). Applicant calls use
// the Response scripts and Screening questions instead.
// Saved in MySQL (python-backend app/services/lead_campaign.py).
import { useEffect, useState } from 'react';
import { LeadCampaign, LeadQuestion, leadCampaignApi, ScreeningRule } from '../utils/outboundApi';

const input = 'w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white focus:border-violet-500 outline-none';
const newId = () => Math.random().toString(36).slice(2, 10);

const RULES: { id: ScreeningRule; label: string }[] = [
  { id: 'note', label: 'Just record the answer' },
  { id: 'yes', label: 'Must answer yes' },
  { id: 'no', label: 'Must answer no' },
];

function Line({ label, hint, value, onChange, rows = 2 }: { label: string; hint?: string; value: string; onChange: (v: string) => void; rows?: number }) {
  return (
    <label className="block text-sm text-gray-300">{label}
      <textarea rows={rows} className={`${input} mt-1 resize-none`} value={value} onChange={(e) => onChange(e.target.value)} />
      {hint && <span className="text-xs text-gray-500">{hint}</span>}
    </label>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-gray-700/70 bg-gray-800/20 p-4 space-y-3">
      <p className="text-sm font-medium text-white"><span className="inline-flex w-6 h-6 rounded-full bg-violet-500/20 text-violet-200 text-xs items-center justify-center mr-2">{n}</span>{title}</p>
      {children}
    </div>
  );
}

export default function LeadCampaignSettings() {
  const [s, setS] = useState<LeadCampaign | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);

  const load = () => leadCampaignApi.get().then((v) => { setS(v); setError(''); setDirty(false); }).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  if (!s) {
    return (
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h3 className="text-lg font-semibold text-white flex items-center gap-2 mb-2"><i className="fa-solid fa-bullseye text-violet-400"></i>Leads campaign script</h3>
        {error ? <p className="text-sm text-amber-300">{error} <button onClick={load} className="underline ml-1">Retry</button></p>
          : <p className="text-sm text-gray-400"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</p>}
      </div>
    );
  }

  const set = (p: Partial<LeadCampaign>) => { setS({ ...s, ...p }); setDirty(true); };
  const setQ = (i: number, p: Partial<LeadQuestion>) => set({ questions: s.questions.map((q, j) => (j === i ? { ...q, ...p } : q)) });
  const move = (i: number, by: number) => {
    const qs = [...s.questions];
    const to = i + by;
    if (to < 0 || to >= qs.length) return;
    [qs[i], qs[to]] = [qs[to], qs[i]];
    set({ questions: qs });
  };

  const save = async () => {
    setSaving(true);
    try {
      setS(await leadCampaignApi.save(s));
      setDirty(false);
      setNote('Leads script saved');
      setTimeout(() => setNote(''), 2500);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-5 relative">
      {note && (
        <div className="absolute top-4 right-4 text-xs bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 px-3 py-1.5 rounded-lg">
          <i className="fa-solid fa-check mr-1.5"></i>{note}
        </div>
      )}
      <div>
        <h3 className="text-lg font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-bullseye text-violet-400"></i>Leads campaign script</h3>
        <p className="text-sm text-gray-400 mt-1 max-w-3xl">
          For people who <span className="text-white">haven't applied</span>: contacts uploaded as <span className="text-white">Leads</span> on
          Outbound Job Calls. Applicants keep the Response scripts and Screening questions in the Scripts tab. Company questions are
          still answered from the Knowledge Base. Placeholders: {'{name}'}, {'{agent}'}, {'{company}'}, {'{postcode}'}.
        </p>
      </div>
      {error && <p className="text-sm text-amber-300">{error}</p>}

      <Step n={1} title="Opening">
        <Line label="What the agent says first" value={s.opening} onChange={(v) => set({ opening: v })} rows={3} />
      </Step>

      <Step n={2} title="Not looking / not interested / just started a new job">
        <Line label="Ask once more" value={s.not_interested_retry} onChange={(v) => set({ not_interested_retry: v })} />
        <Line label="If they still say no" value={s.not_interested_final} onChange={(v) => set({ not_interested_final: v })} />
        <label className="flex items-center gap-2 text-sm text-gray-300">
          <input type="checkbox" checked={s.not_interested_dnc} onChange={(e) => set({ not_interested_dnc: e.target.checked })} className="accent-violet-500" />
          Also put them on the Do Not Call list (off: the usual Not interested hold in GuardRails › Call Rules)
        </label>
      </Step>

      <Step n={3} title="Doesn't want nursing homes">
        <label className="block text-sm text-gray-300">When they say (comma separated)
          <input className={`${input} mt-1`} value={s.no_nursing_homes_match} onChange={(e) => set({ no_nursing_homes_match: e.target.value })} />
        </label>
        <Line label="Ask why" value={s.no_nursing_homes_ask} onChange={(v) => set({ no_nursing_homes_ask: v })} />
        <Line label="A bad experience" hint="If they then agree, the questions follow." value={s.bad_experience_reply} onChange={(v) => set({ bad_experience_reply: v })} />
        <Line label="Doesn't want nursing homes at all (ends the call)" value={s.no_nursing_homes_final} onChange={(v) => set({ no_nursing_homes_final: v })} />
      </Step>

      <Step n={4} title="Questions (looking, or agreed to hear more)">
        <label className="block text-sm text-gray-300">Lead-in when they asked to hear more
          <input className={`${input} mt-1`} value={s.before_questions} onChange={(e) => set({ before_questions: e.target.value })} />
        </label>
        {s.questions.map((q, i) => (
          <div key={q.id} className={`rounded-lg border p-3 space-y-2 ${q.enabled ? 'border-gray-700/80 bg-gray-800/30' : 'border-gray-800 opacity-60'}`}>
            <div className="flex flex-wrap items-center gap-2">
              <input type="checkbox" checked={q.enabled} onChange={(e) => setQ(i, { enabled: e.target.checked })} className="accent-violet-500" title="Ask this question" />
              <span className="text-xs text-gray-500 w-5">{i + 1}.</span>
              <input className={`${input} !py-1.5 flex-1 min-w-[10rem]`} value={q.label} placeholder="Short name" onChange={(e) => setQ(i, { label: e.target.value })} />
              <select className={`${input} !py-1.5 !w-auto`} value={q.rule} onChange={(e) => setQ(i, { rule: e.target.value as ScreeningRule })}>
                {RULES.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
              </select>
              <div className="flex items-center gap-1 ml-auto">
                <button onClick={() => move(i, -1)} disabled={i === 0} className="text-gray-500 hover:text-white disabled:opacity-30 px-1" title="Move up"><i className="fa-solid fa-arrow-up"></i></button>
                <button onClick={() => move(i, 1)} disabled={i === s.questions.length - 1} className="text-gray-500 hover:text-white disabled:opacity-30 px-1" title="Move down"><i className="fa-solid fa-arrow-down"></i></button>
                <button onClick={() => set({ questions: s.questions.filter((_, j) => j !== i) })} className="text-gray-500 hover:text-red-300 px-1" title="Remove"><i className="fa-solid fa-xmark"></i></button>
              </div>
            </div>
            <textarea rows={2} className={`${input} resize-none`} value={q.ask} placeholder="What the agent asks" onChange={(e) => setQ(i, { ask: e.target.value })} />
            {q.rule !== 'note' && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-3 text-xs text-gray-400">
                  If the answer doesn't meet it:
                  <label className="flex items-center gap-1.5"><input type="radio" checked={q.on_fail !== 'follow_up'} onChange={() => setQ(i, { on_fail: 'end' })} className="accent-violet-500" />end the call politely</label>
                  <label className="flex items-center gap-1.5"><input type="radio" checked={q.on_fail === 'follow_up'} onChange={() => setQ(i, { on_fail: 'follow_up' })} className="accent-violet-500" />keep the lead, a recruiter follows it up (Follow-ups page)</label>
                </div>
                <textarea rows={2} className={`${input} resize-none`} value={q.fail_line} placeholder="What the agent says then"
                  onChange={(e) => setQ(i, { fail_line: e.target.value })} />
              </div>
            )}
          </div>
        ))}
        <button onClick={() => set({ questions: [...s.questions, { id: newId(), label: '', ask: '', rule: 'note', need: '', min: 0, enabled: true, on_fail: 'end', fail_line: '' }] })}
          className="text-sm text-violet-300 hover:text-violet-200"><i className="fa-solid fa-plus mr-1.5"></i>Add question</button>
      </Step>

      <Step n={5} title="After the last question">
        <Line label="A live agent is free: say this, then transfer (Agents Setup extensions)" value={s.transfer_line} onChange={(v) => set({ transfer_line: v })} />
        <Line label="No live agents set up: say this instead" value={s.no_transfer_line} onChange={(v) => set({ no_transfer_line: v })} />
      </Step>

      <label className="block text-sm text-gray-300 max-w-xs">Job title for leads without one
        <input className={`${input} mt-1`} value={s.role} onChange={(e) => set({ role: e.target.value })} />
      </label>

      <div className="flex items-center justify-end gap-3 pt-1">
        {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
        <button onClick={load} disabled={!dirty} className="px-4 py-2 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-40">Undo changes</button>
        <button onClick={save} disabled={saving || !dirty}
          className="px-5 py-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50 flex items-center gap-2">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'}`}></i>Save leads script
        </button>
      </div>
    </div>
  );
}
