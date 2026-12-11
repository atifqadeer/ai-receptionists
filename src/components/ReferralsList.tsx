import { useEffect, useState } from 'react';
import { API_BASE } from '../utils/agentApi';
import { tz } from '../utils/time';

// Referrals: people that applicants who were not interested referred on a
// job call (Settings › Agent › Referral Offer).

interface Referral {
  id: string; created_at: string; name: string; phone: string;
  referred_by: string; referred_by_phone: string; job: string; agent: string;
  amount: number; status: string; note: string; queued_call_id: string;
}

const STATUSES: { id: string; label: string; cls: string }[] = [
  { id: 'new', label: 'New', cls: 'bg-sky-500/15 text-sky-300 border-sky-500/30' },
  { id: 'queued', label: 'Queued for a call', cls: 'bg-violet-500/15 text-violet-300 border-violet-500/30' },
  { id: 'contacted', label: 'Contacted', cls: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30' },
  { id: 'placed', label: 'Placed', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' },
  { id: 'reward_paid', label: 'Reward paid', cls: 'bg-emerald-500/15 text-emerald-200 border-emerald-500/40' },
  { id: 'rejected', label: 'Not suitable', cls: 'bg-gray-700/40 text-gray-300 border-gray-600' },
];

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/outbound-agents/referrals${path}`, { ...init, headers: { 'Content-Type': 'application/json' } });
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

const money = (n: number) => `£${Number.isInteger(n) ? n : n.toFixed(2)}`;

export default function ReferralsList() {
  const [items, setItems] = useState<Referral[] | null>(null);
  const [error, setError] = useState('');

  const load = () => request<{ referrals: Referral[] }>('').then((r) => { setItems(r.referrals); setError(''); }).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const setStatus = async (r: Referral, status: string) => {
    try {
      const updated = await request<Referral>(`/${r.id}`, { method: 'PATCH', body: JSON.stringify({ status }) });
      setItems((items || []).map((x) => (x.id === r.id ? updated : x)));
    } catch (e: any) { setError(e.message); }
  };
  const remove = async (r: Referral) => {
    if (!confirm(`Remove the referral of ${r.name || r.phone}?`)) return;
    try {
      await request(`/${r.id}`, { method: 'DELETE' });
      setItems((items || []).filter((x) => x.id !== r.id));
    } catch (e: any) { setError(e.message); }
  };

  if (!items) {
    return <div className="text-sm text-gray-400">{error ? <span className="text-amber-300">{error}</span> : <><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</>}</div>;
  }

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-4">
      <div className="flex items-center gap-3">
        <p className="text-sm text-gray-400 flex-1">
          {items.length} referral{items.length === 1 ? '' : 's'}. Turn the offer on and set the reward in Settings › Agent › Referral Offer.
        </p>
        <button onClick={load} className="px-3 py-1.5 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800">
          <i className="fa-solid fa-rotate mr-1.5"></i>Refresh
        </button>
      </div>
      {error && <p className="text-sm text-red-300"><i className="fa-solid fa-circle-xmark mr-1.5"></i>{error}</p>}
      {items.length === 0 ? (
        <div className="text-sm text-gray-400 border border-dashed border-gray-700 rounded-lg p-8 text-center">
          <i className="fa-solid fa-gift text-2xl text-violet-400 mb-2 block"></i>
          No referrals yet. They appear here when an applicant who isn't interested refers someone on a call.
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-gray-500 border-b border-gray-800">
                <th className="py-2 pr-4">Referred person</th>
                <th className="py-2 pr-4">Referred by</th>
                <th className="py-2 pr-4">Job</th>
                <th className="py-2 pr-4">Reward</th>
                <th className="py-2 pr-4">Status</th>
                <th className="py-2"></th>
              </tr>
            </thead>
            <tbody>
              {items.map((r) => {
                const st = STATUSES.find((s) => s.id === r.status) || STATUSES[0];
                return (
                  <tr key={r.id} className="border-b border-gray-800/70 align-top">
                    <td className="py-3 pr-4">
                      <p className="text-white font-medium">{r.name || '—'}</p>
                      <p className="text-gray-400">{r.phone}</p>
                      <p className="text-xs text-gray-500">{new Date(r.created_at).toLocaleString([], tz())}</p>
                    </td>
                    <td className="py-3 pr-4">
                      <p className="text-gray-200">{r.referred_by || '—'}</p>
                      <p className="text-gray-400">{r.referred_by_phone}</p>
                      {r.agent && <p className="text-xs text-gray-500">Agent: {r.agent}</p>}
                    </td>
                    <td className="py-3 pr-4 text-gray-300">{r.job || '—'}</td>
                    <td className="py-3 pr-4 text-gray-200">{money(r.amount || 0)}</td>
                    <td className="py-3 pr-4">
                      <select value={r.status} onChange={(e) => setStatus(r, e.target.value)}
                        className={`rounded-md border px-2 py-1 text-xs bg-gray-900 outline-none ${st.cls}`}>
                        {STATUSES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
                      </select>
                      {r.note && <p className="text-xs text-amber-300 mt-1">{r.note}</p>}
                    </td>
                    <td className="py-3 text-right">
                      <button onClick={() => remove(r)} title="Remove" className="w-8 h-8 rounded-lg text-gray-500 hover:text-red-300 hover:bg-red-500/10">
                        <i className="fa-solid fa-trash"></i>
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
