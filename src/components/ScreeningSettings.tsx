// Settings > Agent > Scripts > Screening questions: per role (Nurse, Chef...),
// the questions the AI agent asks an interested applicant on a job call.
// Must-pass questions decide whether the applicant is put through to a live
// recruiter; the rest are just written down for the recruiter.
// Saved in MySQL by the backend (python-backend app/services/screening.py).
import { useEffect, useState } from 'react';
import { screeningApi, ScreeningQuestion, ScreeningRole, ScreeningRule, ScreeningSetup } from '../utils/outboundApi';

const input = 'w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white focus:border-violet-500 outline-none';

const RULES: { id: ScreeningRule; label: string; hint: string }[] = [
  { id: 'yes', label: 'Must answer yes', hint: 'e.g. an active NMC PIN' },
  { id: 'no', label: 'Must answer no', hint: 'e.g. any gaps that rule them out' },
  { id: 'min', label: 'Minimum number', hint: 'e.g. at least 1 year of experience' },
  { id: 'note', label: 'Just record the answer', hint: 'e.g. hourly rate, shifts' },
];

const newId = () => Math.random().toString(36).slice(2, 10);
const blankQuestion = (): ScreeningQuestion => ({ id: newId(), label: '', ask: '', rule: 'note', need: '', min: 0, enabled: true });

export default function ScreeningSettings() {
  const [setup, setSetup] = useState<ScreeningSetup | null>(null);
  const [roleIdx, setRoleIdx] = useState(0);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [tryQ, setTryQ] = useState('');
  const [tryText, setTryText] = useState('');
  const [tryResult, setTryResult] = useState('');

  const load = () => screeningApi.get().then((s) => { setSetup(s); setError(''); setDirty(false); })
    .catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  if (!setup) {
    return (
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h3 className="text-lg font-semibold text-white flex items-center gap-2 mb-2">
          <i className="fa-solid fa-list-check text-violet-400"></i>Screening questions
        </h3>
        {error ? <p className="text-sm text-amber-300">{error} <button onClick={load} className="underline ml-1">Retry</button></p>
          : <p className="text-sm text-gray-400"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</p>}
      </div>
    );
  }

  const change = (s: ScreeningSetup) => { setSetup(s); setDirty(true); };
  const role: ScreeningRole | undefined = setup.roles[roleIdx] ?? setup.roles[0];
  const setRole = (r: Partial<ScreeningRole>) =>
    change({ ...setup, roles: setup.roles.map((x, i) => (x === role ? { ...x, ...r } : x)) });
  const setQuestion = (qi: number, q: Partial<ScreeningQuestion>) =>
    role && setRole({ questions: role.questions.map((x, i) => (i === qi ? { ...x, ...q } : x)) });
  const move = (qi: number, by: number) => {
    if (!role) return;
    const qs = [...role.questions];
    const to = qi + by;
    if (to < 0 || to >= qs.length) return;
    [qs[qi], qs[to]] = [qs[to], qs[qi]];
    setRole({ questions: qs });
  };
  const addRole = () => {
    const roles = [...setup.roles, { id: newId(), name: 'New role', enabled: true, match: '', questions: [blankQuestion()] }];
    change({ ...setup, roles });
    setRoleIdx(roles.length - 1);
  };
  const removeRole = () => {
    if (!role || !window.confirm(`Remove the ${role.name} screening questions?`)) return;
    change({ ...setup, roles: setup.roles.filter((r) => r !== role) });
    setRoleIdx(0);
  };

  const save = async () => {
    setSaving(true);
    try {
      setSetup(await screeningApi.save(setup));
      setDirty(false);
      setNote('Screening questions saved');
      setTimeout(() => setNote(''), 2500);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const tryAnswer = async () => {
    const q = role?.questions.find((x) => x.id === tryQ) || role?.questions[0];
    if (!q || !tryText.trim()) return;
    try {
      const r = await screeningApi.check(q.rule, q.min, tryText);
      setTryResult(r.result === 'noted' ? `Recorded as: "${r.value}"`
        : r.result === 'unclear' ? 'Unclear: the agent would ask again once, then leave it for a recruiter to check.'
          : `Read as "${r.value}": ${r.result === 'pass' ? 'passes' : 'fails'} this question.`);
    } catch (e: any) {
      setTryResult(e.message);
    }
  };

  const mustPass = role?.questions.filter((q) => q.enabled && q.rule !== 'note').length ?? 0;
  const asked = role?.questions.filter((q) => q.enabled).length ?? 0;

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-5 relative">
      {note && (
        <div className="absolute top-4 right-4 text-xs bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 px-3 py-1.5 rounded-lg">
          <i className="fa-solid fa-check mr-1.5"></i>{note}
        </div>
      )}
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-lg font-semibold text-white flex items-center gap-2">
            <i className="fa-solid fa-list-check text-violet-400"></i>Screening questions
          </h3>
          <p className="text-sm text-gray-400 mt-1 max-w-3xl">
            Once someone says they're interested in this role (on job calls, inbound calls and website chats), the agent asks
            these questions one at a time. They replace the role knowledge document's own screening questions.
            Only an applicant who passes every <span className="text-white">must-pass</span> question is put through to a live
            recruiter (Agents Setup). A failed answer ends the call politely as <span className="text-amber-300">Not qualified</span>;
            an answer still unclear after asking twice goes to a recruiter to call back.
          </p>
        </div>
        <label className="flex items-center gap-2 text-sm text-gray-300 shrink-0">
          <input type="checkbox" checked={setup.enabled} onChange={(e) => change({ ...setup, enabled: e.target.checked })}
            className="accent-violet-500" />
          Screening on
        </label>
      </div>

      {error && <p className="text-sm text-amber-300">{error}</p>}

      {/* Roles */}
      <div className="flex flex-wrap items-center gap-2">
        {setup.roles.map((r, i) => (
          <button key={r.id} onClick={() => setRoleIdx(i)}
            className={`px-3 py-1.5 rounded-lg text-sm border transition-all ${r === role
              ? 'border-violet-500 bg-violet-500/15 text-white' : 'border-gray-700 text-gray-400 hover:text-gray-200'} ${r.enabled ? '' : 'opacity-50'}`}>
            {r.name || 'Unnamed'}
          </button>
        ))}
        <button onClick={addRole} className="px-3 py-1.5 rounded-lg text-sm border border-dashed border-gray-700 text-gray-400 hover:text-white hover:border-gray-500">
          <i className="fa-solid fa-plus mr-1.5"></i>Add role
        </button>
      </div>

      {!role ? (
        <p className="text-sm text-gray-500">No roles yet: add one to screen its applicants.</p>
      ) : (
        <div className={`space-y-4 ${setup.enabled ? '' : 'opacity-60'}`}>
          <div className="grid grid-cols-1 md:grid-cols-[1fr_2fr_auto] gap-3 items-end">
            <label className="text-xs text-gray-400">Role
              <input className={`${input} mt-1`} value={role.name} onChange={(e) => setRole({ name: e.target.value })} />
            </label>
            <label className="text-xs text-gray-400">Used for jobs whose title contains (comma separated)
              <input className={`${input} mt-1`} value={role.match} placeholder="nurse, nursing, rgn"
                onChange={(e) => setRole({ match: e.target.value })} />
            </label>
            <div className="flex items-center gap-3 pb-2">
              <label className="flex items-center gap-1.5 text-sm text-gray-300">
                <input type="checkbox" checked={role.enabled} onChange={(e) => setRole({ enabled: e.target.checked })} className="accent-violet-500" />On
              </label>
              <button onClick={removeRole} className="text-gray-500 hover:text-red-300 text-sm" title="Remove this role">
                <i className="fa-solid fa-trash"></i>
              </button>
            </div>
          </div>
          <p className="text-xs text-gray-500">
            The agent asks {asked} question{asked === 1 ? '' : 's'} ({mustPass} must-pass). Keep it to about 6–8 so the call
            stays short; untick the rest for the recruiter to cover after the transfer.
          </p>

          <div className="space-y-2">
            {role.questions.map((q, qi) => (
              <div key={q.id} className={`rounded-lg border p-3 space-y-2 ${q.enabled ? 'border-gray-700/80 bg-gray-800/30' : 'border-gray-800 opacity-60'}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <input type="checkbox" checked={q.enabled} onChange={(e) => setQuestion(qi, { enabled: e.target.checked })}
                    className="accent-violet-500" title="Ask this question" />
                  <span className="text-xs text-gray-500 w-5">{qi + 1}.</span>
                  <input className={`${input} !py-1.5 flex-1 min-w-[10rem]`} value={q.label} placeholder="Short name, e.g. NMC PIN"
                    onChange={(e) => setQuestion(qi, { label: e.target.value })} />
                  <select className={`${input} !py-1.5 !w-auto`} value={q.rule}
                    onChange={(e) => setQuestion(qi, { rule: e.target.value as ScreeningRule })}>
                    {RULES.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
                  </select>
                  {q.rule !== 'note' && <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300">must pass</span>}
                  <div className="flex items-center gap-1 ml-auto">
                    <button onClick={() => move(qi, -1)} disabled={qi === 0} className="text-gray-500 hover:text-white disabled:opacity-30 px-1" title="Move up"><i className="fa-solid fa-arrow-up"></i></button>
                    <button onClick={() => move(qi, 1)} disabled={qi === role.questions.length - 1} className="text-gray-500 hover:text-white disabled:opacity-30 px-1" title="Move down"><i className="fa-solid fa-arrow-down"></i></button>
                    <button onClick={() => setRole({ questions: role.questions.filter((_, i) => i !== qi) })} className="text-gray-500 hover:text-red-300 px-1" title="Remove"><i className="fa-solid fa-xmark"></i></button>
                  </div>
                </div>
                <textarea rows={2} className={`${input} resize-none`} value={q.ask} placeholder="What the agent says, in a friendly way"
                  onChange={(e) => setQuestion(qi, { ask: e.target.value })} />
                {q.rule !== 'note' && (
                  <div className="flex flex-wrap items-center gap-3">
                    {q.rule === 'min' && (
                      <label className="text-xs text-gray-400 flex items-center gap-2">At least
                        <input type="number" min={0} step={0.5} className={`${input} !py-1 !w-20`} value={q.min}
                          onChange={(e) => setQuestion(qi, { min: Number(e.target.value) })} />
                        years
                      </label>
                    )}
                    <label className="text-xs text-gray-400 flex items-center gap-2 flex-1 min-w-[16rem]">If they don't pass, the agent says the role needs
                      <input className={`${input} !py-1 flex-1`} value={q.need} placeholder={RULES.find((r) => r.id === q.rule)?.hint}
                        onChange={(e) => setQuestion(qi, { need: e.target.value })} />
                    </label>
                  </div>
                )}
              </div>
            ))}
            <button onClick={() => setRole({ questions: [...role.questions, blankQuestion()] })}
              className="text-sm text-violet-300 hover:text-violet-200"><i className="fa-solid fa-plus mr-1.5"></i>Add question</button>
          </div>

          {/* Try how an answer is understood */}
          <div className="rounded-lg border border-gray-800 bg-gray-950/40 p-3 space-y-2">
            <p className="text-xs text-gray-400"><i className="fa-solid fa-flask mr-1.5"></i>Try an answer (the way the agent reads it on the Standard voice; the Deepgram Voice Agent's AI decides itself)</p>
            <div className="flex flex-wrap gap-2">
              <select className={`${input} !w-auto !py-1.5`} value={tryQ || role.questions[0]?.id}
                onChange={(e) => { setTryQ(e.target.value); setTryResult(''); }}>
                {role.questions.map((q) => <option key={q.id} value={q.id}>{q.label || q.ask.slice(0, 30)}</option>)}
              </select>
              <input className={`${input} !py-1.5 flex-1 min-w-[12rem]`} value={tryText} placeholder={'e.g. "yeah it\'s all up to date"'}
                onChange={(e) => { setTryText(e.target.value); setTryResult(''); }} onKeyDown={(e) => { if (e.key === 'Enter') tryAnswer(); }} />
              <button onClick={tryAnswer} className="px-3 py-1.5 rounded-lg border border-gray-700 text-sm text-gray-300 hover:text-white">Try</button>
            </div>
            {tryResult && <p className="text-sm text-gray-200">{tryResult}</p>}
          </div>
        </div>
      )}

      <div className="flex items-center justify-end gap-3 pt-1">
        {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
        <button onClick={load} disabled={!dirty} className="px-4 py-2 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-40">Undo changes</button>
        <button onClick={save} disabled={saving || !dirty}
          className="px-5 py-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50 flex items-center gap-2">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'}`}></i>Save screening questions
        </button>
      </div>
    </div>
  );
}
