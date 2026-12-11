// Settings > Agent > Scripts > Leads campaign: the headhunting call script for
// people who haven't applied (contacts uploaded as "Leads"). Applicant calls use
// the Response scripts and Screening questions instead.
// Several campaigns, each in its own accordion with an on/off switch (saved
// at once); a campaign that is off has its queued calls held.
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

function Switch({ on, onChange, title }: { on: boolean; onChange: (v: boolean) => void; title?: string }) {
  return (
    <button type="button" aria-pressed={on} title={title} onClick={(e) => { e.stopPropagation(); onChange(!on); }}
      className={`relative w-11 h-6 rounded-full transition-all shrink-0 ${on ? 'bg-emerald-500' : 'bg-gray-700'}`}>
      <span className="absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white transition-transform" style={{ transform: on ? 'translateX(20px)' : 'none' }}></span>
    </button>
  );
}

// The script of one campaign (the accordion's body).
function CampaignEditor({ s, onChange }: { s: LeadCampaign; onChange: (c: LeadCampaign) => void }) {
  const set = (p: Partial<LeadCampaign>) => onChange({ ...s, ...p });
  const setQ = (i: number, p: Partial<LeadQuestion>) => set({ questions: s.questions.map((q, j) => (j === i ? { ...q, ...p } : q)) });
  const move = (i: number, by: number) => {
    const qs = [...s.questions];
    const to = i + by;
    if (to < 0 || to >= qs.length) return;
    [qs[i], qs[to]] = [qs[to], qs[i]];
    set({ questions: qs });
  };

  return (
    <div className="space-y-5">
      <label className="block text-sm text-gray-300 max-w-md">Campaign name
        <input className={`${input} mt-1`} value={s.name} placeholder="e.g. Nurses - nursing homes" onChange={(e) => set({ name: e.target.value })} />
        <span className="text-xs text-gray-500">Shown when you upload contacts; a CSV Campaign column with this name also picks it.</span>
      </label>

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

    </div>
  );
}

type Item = LeadCampaign & { _key: string };
const withKey = (c: LeadCampaign): Item => ({ ...c, _key: c.id || newId() });
const strip = ({ _key, ...c }: Item): LeadCampaign => c;

export default function LeadCampaignSettings() {
  const [items, setItems] = useState<Item[] | null>(null);
  const [template, setTemplate] = useState<LeadCampaign | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);

  const flash = (text: string) => { setNote(text); setTimeout(() => setNote(''), 2500); };
  const load = () => leadCampaignApi.get().then((v) => {
    setItems(v.campaigns.map(withKey)); setTemplate(v.template); setError(''); setDirty(false);
  }).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  if (!items) {
    return (
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h3 className="text-lg font-semibold text-white flex items-center gap-2 mb-2"><i className="fa-solid fa-bullseye text-violet-400"></i>Lead generation campaigns</h3>
        {error ? <p className="text-sm text-amber-300">{error} <button onClick={load} className="underline ml-1">Retry</button></p>
          : <p className="text-sm text-gray-400"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</p>}
      </div>
    );
  }

  const update = (key: string, c: LeadCampaign) => { setItems(items.map((x) => (x._key === key ? { ...c, _key: key } : x))); setDirty(true); };

  // The on/off switch saves straight away (a campaign not saved yet: with Save).
  const toggle = async (it: Item, on: boolean) => {
    setItems((cur) => cur && cur.map((x) => (x._key === it._key ? { ...x, enabled: on } : x)));
    if (!it.id) { setDirty(true); return; }
    try {
      await leadCampaignApi.setEnabled(it.id, on);
      flash(`${it.name || 'Campaign'} switched ${on ? 'on' : 'off'}`);
    } catch (e: any) {
      setItems((cur) => cur && cur.map((x) => (x._key === it._key ? { ...x, enabled: !on } : x)));
      setError(e.message);
    }
  };

  const add = (from?: LeadCampaign) => {
    const base = from ?? template;
    if (!base) return;
    const it = withKey({ ...JSON.parse(JSON.stringify(base)), id: '', enabled: false,
      name: from ? `${from.name} (copy)` : `Campaign ${items.length + 1}` });
    setItems([...items, it]);
    setOpen(it._key);
    setDirty(true);
  };

  const remove = (it: Item) => {
    if (items.length === 1) { setError('Keep at least one campaign: switch it off instead.'); return; }
    if (!window.confirm(`Delete the campaign "${it.name}"? Its queued leads then use the first campaign that is on. This is saved with Save campaigns.`)) return;
    setItems(items.filter((x) => x._key !== it._key));
    setDirty(true);
  };

  const save = async () => {
    const unnamed = items.find((x) => !x.name.trim());
    if (unnamed) { setError('Every campaign needs a name.'); setOpen(unnamed._key); return; }
    setSaving(true);
    setError('');
    try {
      const openIndex = items.findIndex((x) => x._key === open);
      const v = await leadCampaignApi.save(items.map(strip));
      const next = v.campaigns.map(withKey);
      setItems(next);
      setTemplate(v.template);
      setOpen(openIndex >= 0 && next[openIndex] ? next[openIndex]._key : null);
      setDirty(false);
      flash('Campaigns saved');
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const onCount = items.filter((x) => x.enabled).length;

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-5 relative">
      {note && (
        <div className="absolute top-4 right-4 text-xs bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 px-3 py-1.5 rounded-lg">
          <i className="fa-solid fa-check mr-1.5"></i>{note}
        </div>
      )}
      <div>
        <h3 className="text-lg font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-bullseye text-violet-400"></i>Lead generation campaigns</h3>
        <p className="text-sm text-gray-400 mt-1 max-w-3xl">
          For people who <span className="text-white">haven't applied</span>. Each campaign has its own script and questions; pick the campaign
          when you upload contacts on Outbound Job Calls. The switch turns a campaign on or off straight away: calls of a campaign that is
          off stay in the queue and are not dialled. Applicants keep the Response scripts and Screening questions in the Scripts tab.
          Placeholders: {'{name}'}, {'{agent}'}, {'{company}'}, {'{postcode}'}.
        </p>
        <p className="text-xs text-gray-500 mt-2">{items.length} campaign{items.length === 1 ? '' : 's'}, {onCount} on</p>
      </div>
      {error && <p className="text-sm text-amber-300">{error}</p>}

      <div className="space-y-3">
        {items.map((it) => {
          const isOpen = open === it._key;
          const asked = it.questions.filter((q) => q.enabled).length;
          return (
            <div key={it._key} className={`rounded-xl border ${isOpen ? 'border-violet-500/50' : 'border-gray-700/70'} ${it.enabled ? 'bg-gray-800/20' : 'bg-gray-900/60'}`}>
              <div role="button" tabIndex={0} onClick={() => setOpen(isOpen ? null : it._key)}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpen(isOpen ? null : it._key); } }}
                className="flex items-center gap-3 px-4 py-3 cursor-pointer select-none">
                <i className={`fa-solid fa-chevron-right text-gray-500 text-xs transition-transform ${isOpen ? 'rotate-90' : ''}`}></i>
                <div className="flex-1 min-w-0">
                  <p className={`text-sm font-medium truncate ${it.enabled ? 'text-white' : 'text-gray-400'}`}>{it.name || 'Untitled campaign'}</p>
                  <p className="text-xs text-gray-500 truncate">
                    {it.role} · {asked} question{asked === 1 ? '' : 's'}{!it.id && <span className="text-amber-300"> · not saved yet</span>}
                  </p>
                </div>
                <span className={`text-[10px] uppercase px-2 py-0.5 rounded-full border ${it.enabled ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' : 'bg-gray-700/40 text-gray-400 border-gray-600'}`}>
                  {it.enabled ? 'On' : 'Off'}
                </span>
                <Switch on={it.enabled} onChange={(v) => toggle(it, v)} title={it.enabled ? 'Switch this campaign off' : 'Switch this campaign on'} />
                <button onClick={(e) => { e.stopPropagation(); add(strip(it)); }} className="text-gray-500 hover:text-white px-1" title="Duplicate"><i className="fa-regular fa-copy"></i></button>
                <button onClick={(e) => { e.stopPropagation(); remove(it); }} className="text-gray-500 hover:text-red-300 px-1" title="Delete"><i className="fa-solid fa-trash-can"></i></button>
              </div>
              {isOpen && (
                <div className="border-t border-gray-700/60 p-4">
                  <CampaignEditor s={strip(it)} onChange={(c) => update(it._key, c)} />
                </div>
              )}
            </div>
          );
        })}
      </div>

      <button onClick={() => add()} className="text-sm text-violet-300 hover:text-violet-200">
        <i className="fa-solid fa-plus mr-1.5"></i>New campaign
      </button>

      <div className="flex items-center justify-end gap-3 pt-1">
        {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
        <button onClick={load} disabled={!dirty} className="px-4 py-2 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-40">Undo changes</button>
        <button onClick={save} disabled={saving || !dirty}
          className="px-5 py-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50 flex items-center gap-2">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'}`}></i>Save campaigns
        </button>
      </div>
    </div>
  );
}
