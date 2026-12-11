// Settings > Agent > Scripts > Response scripts: what the agent says when someone
// is interested, not interested or unsure, and its rebuttal to each objection
// (pay, distance, shifts, no CV...). Used on job calls, inbound calls and website
// chats alike. Questions about the company are answered from the Knowledge Base,
// never from here. Saved in MySQL (python-backend app/services/call_scripts.py).
import { useEffect, useState } from 'react';
import { ObjectionScript, ResponseScripts, responseScriptsApi } from '../utils/outboundApi';

const input = 'w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white focus:border-violet-500 outline-none';
const newId = () => Math.random().toString(36).slice(2, 10);

const REPLIES: { key: 'interested' | 'not_interested' | 'unsure'; label: string; hint: string }[] = [
  { key: 'interested', label: 'Interested', hint: 'Said first when they say yes. For a role with screening questions, the questions follow.' },
  { key: 'not_interested', label: 'Not interested', hint: 'Said when they decline (the referral offer, if on, follows on job calls).' },
  { key: 'unsure', label: 'Unsure', hint: 'Said once when they say "maybe" or "I\'m not sure".' },
];

export default function ResponseScriptsSettings() {
  const [scripts, setScripts] = useState<ResponseScripts | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [tryText, setTryText] = useState('');
  const [tryResult, setTryResult] = useState('');

  const load = () => responseScriptsApi.get().then((s) => { setScripts(s); setError(''); setDirty(false); })
    .catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  if (!scripts) {
    return (
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
        <h3 className="text-lg font-semibold text-white flex items-center gap-2 mb-2">
          <i className="fa-solid fa-reply text-violet-400"></i>Response scripts
        </h3>
        {error ? <p className="text-sm text-amber-300">{error} <button onClick={load} className="underline ml-1">Retry</button></p>
          : <p className="text-sm text-gray-400"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</p>}
      </div>
    );
  }

  const change = (s: ResponseScripts) => { setScripts(s); setDirty(true); };
  const setObjection = (i: number, o: Partial<ObjectionScript>) =>
    change({ ...scripts, objections: scripts.objections.map((x, j) => (j === i ? { ...x, ...o } : x)) });

  const save = async () => {
    setSaving(true);
    try {
      setScripts(await responseScriptsApi.save(scripts));
      setDirty(false);
      setNote('Response scripts saved');
      setTimeout(() => setNote(''), 2500);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const tryIt = async () => {
    if (!tryText.trim()) return;
    try {
      const r = await responseScriptsApi.check(tryText);
      setTryResult(r.objection ? `Objection "${r.objection.label}": ${r.objection.reply}`
        : 'No objection script matches: the agent treats it as a question (Knowledge Base) or the conversation.');
    } catch (e: any) {
      setTryResult(e.message);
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
        <h3 className="text-lg font-semibold text-white flex items-center gap-2">
          <i className="fa-solid fa-reply text-violet-400"></i>Response scripts
        </h3>
        <p className="text-sm text-gray-400 mt-1 max-w-3xl">
          What the agent says when someone is interested, not interested or unsure, and how it answers objections. Used on
          job calls, inbound calls and website chats. Questions <span className="text-white">about the company</span> (who you
          are, services, hours, pay, requirements) are always answered from the <span className="text-white">Knowledge Base</span>,
          not from here.
        </p>
      </div>

      {error && <p className="text-sm text-amber-300">{error}</p>}

      <div className="space-y-3">
        {REPLIES.map((r) => (
          <label key={r.key} className="block text-sm font-medium text-gray-300">{r.label}
            <textarea rows={2} className={`${input} mt-1 resize-none font-normal`} value={scripts[r.key]}
              onChange={(e) => change({ ...scripts, [r.key]: e.target.value })} />
            <span className="text-xs text-gray-500 font-normal">{r.hint}</span>
          </label>
        ))}
      </div>

      <div className="space-y-2">
        <p className="text-sm font-medium text-gray-300">Objections and rebuttals</p>
        <p className="text-xs text-gray-500">The agent gives the rebuttal once when the person raises the concern; if they still
          say no, it accepts politely.</p>
        {scripts.objections.map((o, i) => (
          <div key={o.id} className={`rounded-lg border p-3 space-y-2 ${o.enabled ? 'border-gray-700/80 bg-gray-800/30' : 'border-gray-800 opacity-60'}`}>
            <div className="flex flex-wrap items-center gap-2">
              <input type="checkbox" checked={o.enabled} onChange={(e) => setObjection(i, { enabled: e.target.checked })}
                className="accent-violet-500" title="Use this rebuttal" />
              <input className={`${input} !py-1.5 !w-56`} value={o.label} placeholder="Name, e.g. Pay too low"
                onChange={(e) => setObjection(i, { label: e.target.value })} />
              <input className={`${input} !py-1.5 flex-1 min-w-[12rem]`} value={o.match}
                placeholder="When they say (comma separated), e.g. too far, long commute"
                onChange={(e) => setObjection(i, { match: e.target.value })} />
              <button onClick={() => change({ ...scripts, objections: scripts.objections.filter((_, j) => j !== i) })}
                className="text-gray-500 hover:text-red-300 px-1" title="Remove"><i className="fa-solid fa-xmark"></i></button>
            </div>
            <textarea rows={2} className={`${input} resize-none`} value={o.reply} placeholder="What the agent says"
              onChange={(e) => setObjection(i, { reply: e.target.value })} />
          </div>
        ))}
        <button onClick={() => change({ ...scripts, objections: [...scripts.objections,
          { id: newId(), label: '', match: '', reply: '', enabled: true }] })}
          className="text-sm text-violet-300 hover:text-violet-200"><i className="fa-solid fa-plus mr-1.5"></i>Add objection</button>
      </div>

      <div className="rounded-lg border border-gray-800 bg-gray-950/40 p-3 space-y-2">
        <p className="text-xs text-gray-400"><i className="fa-solid fa-flask mr-1.5"></i>Try a sentence (saved scripts)</p>
        <div className="flex flex-wrap gap-2">
          <input className={`${input} !py-1.5 flex-1 min-w-[12rem]`} value={tryText} placeholder={'e.g. "it\'s too far for me"'}
            onChange={(e) => { setTryText(e.target.value); setTryResult(''); }} onKeyDown={(e) => { if (e.key === 'Enter') tryIt(); }} />
          <button onClick={tryIt} className="px-3 py-1.5 rounded-lg border border-gray-700 text-sm text-gray-300 hover:text-white">Try</button>
        </div>
        {tryResult && <p className="text-sm text-gray-200">{tryResult}</p>}
      </div>

      <div className="flex items-center justify-end gap-3 pt-1">
        {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
        <button onClick={load} disabled={!dirty} className="px-4 py-2 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-40">Undo changes</button>
        <button onClick={save} disabled={saving || !dirty}
          className="px-5 py-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50 flex items-center gap-2">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'}`}></i>Save response scripts
        </button>
      </div>
    </div>
  );
}
