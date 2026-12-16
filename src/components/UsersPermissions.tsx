import { useEffect, useState } from 'react';
import { API_BASE } from '../utils/agentApi';
import { AuthUser } from '../utils/auth';
import { tz } from '../utils/time';

// Users & Permissions (super admin only; backend app/api/users_routes.py).
// A super admin has every permission automatically. Every other user only
// sees the main-menu items ticked here for them.

interface Permission { key: string; label: string }
interface UserRow {
  id: number; email: string; name: string; role: string; permissions: string[];
  is_active: boolean; created_at: string | null; last_login_at: string | null;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}/api/users${path}`, { ...init, headers: { 'Content-Type': 'application/json' } });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as any)?.detail || `The backend answered ${res.status}`);
  return data as T;
}

const isSuper = (role: string) => role === 'super_admin';
const roleLabel = (role: string) => (isSuper(role) ? 'Super admin' : 'User');
const input = 'w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white focus:outline-none focus:border-violet-500';

type Draft = { id?: number; email: string; name: string; password: string; role: string; permissions: string[]; is_active: boolean };
const blank = (): Draft => ({ email: '', name: '', password: '', role: 'user', permissions: ['dashboard'], is_active: true });

export default function UsersPermissions({ me }: { me: AuthUser }) {
  const [users, setUsers] = useState<UserRow[] | null>(null);
  const [perms, setPerms] = useState<Permission[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);

  const load = () => call<{ users: UserRow[]; permissions: Permission[] }>('')
    .then((r) => { setUsers(r.users); setPerms(r.permissions); setError(''); })
    .catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const flash = (t: string) => { setNotice(t); setTimeout(() => setNotice(''), 3000); };

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    try {
      const body: any = { name: draft.name, role: draft.role, permissions: draft.permissions, is_active: draft.is_active };
      if (draft.password) body.password = draft.password;
      if (draft.id) {
        await call(`/${draft.id}`, { method: 'PATCH', body: JSON.stringify(body) });
        flash(`${draft.email} saved.`);
      } else {
        await call('', { method: 'POST', body: JSON.stringify({ ...body, email: draft.email }) });
        flash(`${draft.email} added.`);
      }
      setDraft(null);
      load();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  const toggleActive = async (u: UserRow) => {
    try { await call(`/${u.id}`, { method: 'PATCH', body: JSON.stringify({ is_active: !u.is_active }) }); load(); }
    catch (e: any) { setError(e.message); }
  };

  const remove = async (u: UserRow) => {
    if (!window.confirm(`Delete the account ${u.email}?\n\nThey won't be able to sign in any more. This can't be undone.`)) return;
    try { await call(`/${u.id}`, { method: 'DELETE' }); flash(`${u.email} deleted.`); load(); }
    catch (e: any) { setError(e.message); }
  };

  const togglePerm = (key: string) => draft && setDraft({
    ...draft,
    permissions: draft.permissions.includes(key) ? draft.permissions.filter((p) => p !== key) : [...draft.permissions, key],
  });

  const when = (v: string | null) => (v ? new Date(v).toLocaleString('en-GB', tz({ dateStyle: 'medium', timeStyle: 'short' })) : 'Never');

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3">
        <p className="text-sm text-gray-400 max-w-2xl">
          Super admins have every permission automatically. For each user, tick the menu items they may open;
          everything else is hidden from their menu and refused by the backend.
        </p>
        <button onClick={() => setDraft(blank())}
          className="px-4 py-2 rounded-lg text-sm font-medium bg-gradient-to-r from-violet-600 to-indigo-600 text-white hover:from-violet-700 hover:to-indigo-700 flex items-center gap-2 shrink-0">
          <i className="fa-solid fa-user-plus"></i>Add user
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center justify-between gap-3">
          <span>{error}</span>
          <button onClick={() => setError('')} className="text-red-300 hover:text-white" aria-label="Dismiss"><i className="fa-solid fa-xmark"></i></button>
        </div>
      )}
      {notice && <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-300">{notice}</div>}

      {draft && (
        <div className="rounded-xl border border-violet-500/30 bg-gray-900 p-5 space-y-5">
          <h3 className="text-base font-semibold text-white">{draft.id ? `Edit ${draft.email}` : 'New user'}</h3>
          <div className="grid md:grid-cols-2 gap-4">
            <label className="space-y-1.5 text-sm text-gray-300">
              <span>Email</span>
              <input className={input} type="email" value={draft.email} disabled={!!draft.id}
                onChange={(e) => setDraft({ ...draft, email: e.target.value })} />
            </label>
            <label className="space-y-1.5 text-sm text-gray-300">
              <span>Name</span>
              <input className={input} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </label>
            <label className="space-y-1.5 text-sm text-gray-300">
              <span>{draft.id ? 'New password (leave empty to keep it)' : 'Password'}</span>
              <input className={input} type="password" autoComplete="new-password" value={draft.password}
                onChange={(e) => setDraft({ ...draft, password: e.target.value })} />
              <span className="block text-xs text-gray-500">At least 8 characters, with letters and numbers.</span>
            </label>
            <label className="space-y-1.5 text-sm text-gray-300">
              <span>Role</span>
              <select className={input} value={draft.role} disabled={draft.email === me.email}
                onChange={(e) => setDraft({ ...draft, role: e.target.value })}>
                <option value="user">User (only the permissions below)</option>
                <option value="super_admin">Super admin (every permission)</option>
              </select>
            </label>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-gray-300">Menu permissions</p>
              {!isSuper(draft.role) && (
                <div className="flex gap-3 text-xs">
                  <button onClick={() => setDraft({ ...draft, permissions: perms.map((p) => p.key) })} className="text-violet-300 hover:text-violet-200">Select all</button>
                  <button onClick={() => setDraft({ ...draft, permissions: [] })} className="text-gray-400 hover:text-gray-200">Clear</button>
                </div>
              )}
            </div>
            {isSuper(draft.role) && <p className="text-xs text-violet-300">Super admins get every permission automatically, including ones added later.</p>}
            <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-2">
              {perms.map((p) => {
                const on = isSuper(draft.role) || draft.permissions.includes(p.key);
                return (
                  <label key={p.key} className={`flex items-center gap-2.5 rounded-lg border px-3 py-2 text-sm ${
                    on ? 'border-violet-500/40 bg-violet-500/10 text-white' : 'border-gray-800 bg-gray-950 text-gray-400'
                  } ${isSuper(draft.role) ? 'opacity-70 cursor-not-allowed' : 'cursor-pointer'}`}>
                    <input type="checkbox" className="accent-violet-500" checked={on} disabled={isSuper(draft.role)} onChange={() => togglePerm(p.key)} />
                    {p.label}
                  </label>
                );
              })}
            </div>
          </div>

          <div className="flex gap-2 justify-end">
            <button onClick={() => setDraft(null)} className="px-4 py-2 rounded-lg text-sm text-gray-300 hover:bg-gray-800">Cancel</button>
            <button onClick={save} disabled={saving || !draft.email.trim() || (!draft.id && !draft.password)}
              className="px-4 py-2 rounded-lg text-sm font-medium bg-violet-600 text-white hover:bg-violet-700 disabled:opacity-50">
              {saving ? 'Saving…' : draft.id ? 'Save changes' : 'Add user'}
            </button>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-gray-800 bg-gray-900 overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-xs uppercase tracking-wide text-gray-500 border-b border-gray-800">
            <tr>
              <th className="text-left px-4 py-3">User</th>
              <th className="text-left px-4 py-3">Role</th>
              <th className="text-left px-4 py-3">Permissions</th>
              <th className="text-left px-4 py-3">Last sign-in</th>
              <th className="text-left px-4 py-3">Status</th>
              <th className="px-4 py-3"></th>
            </tr>
          </thead>
          <tbody>
            {users === null && !error && (
              <tr><td colSpan={6} className="px-4 py-6 text-center text-gray-500"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading…</td></tr>
            )}
            {(users || []).map((u) => (
              <tr key={u.id} className="border-b border-gray-800 last:border-0 align-top">
                <td className="px-4 py-3">
                  <p className="text-white">{u.name || '—'}{u.email === me.email && <span className="ml-2 text-xs text-gray-500">(you)</span>}</p>
                  <p className="text-xs text-gray-400">{u.email}</p>
                </td>
                <td className="px-4 py-3">
                  <span className={`text-[11px] uppercase tracking-wide px-1.5 py-0.5 rounded ${isSuper(u.role) ? 'bg-violet-500/15 text-violet-300' : 'bg-gray-800 text-gray-300'}`}>{roleLabel(u.role)}</span>
                </td>
                <td className="px-4 py-3 max-w-md">
                  {isSuper(u.role) ? <span className="text-xs text-violet-300">All permissions</span>
                    : u.permissions.length === 0 ? <span className="text-xs text-amber-300">None: they can't open any page</span>
                    : (
                      <div className="flex flex-wrap gap-1">
                        {u.permissions.map((k) => (
                          <span key={k} className="text-[11px] px-1.5 py-0.5 rounded bg-gray-800 text-gray-300">{perms.find((p) => p.key === k)?.label || k}</span>
                        ))}
                      </div>
                    )}
                </td>
                <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{when(u.last_login_at)}</td>
                <td className="px-4 py-3">
                  <span className={`text-xs ${u.is_active ? 'text-emerald-300' : 'text-gray-500'}`}>{u.is_active ? 'Active' : 'Switched off'}</span>
                </td>
                <td className="px-4 py-3 whitespace-nowrap text-right space-x-1">
                  <button title="Edit" aria-label={`Edit ${u.email}`}
                    onClick={() => setDraft({ id: u.id, email: u.email, name: u.name, password: '', role: u.role, permissions: u.permissions, is_active: u.is_active })}
                    className="w-8 h-8 rounded-lg text-gray-400 hover:text-white hover:bg-gray-800"><i className="fa-solid fa-pen text-xs"></i></button>
                  {u.email !== me.email && (
                    <>
                      <button title={u.is_active ? 'Switch off' : 'Switch on'} aria-label={u.is_active ? `Switch off ${u.email}` : `Switch on ${u.email}`}
                        onClick={() => toggleActive(u)}
                        className="w-8 h-8 rounded-lg text-gray-400 hover:text-white hover:bg-gray-800"><i className={`fa-solid ${u.is_active ? 'fa-user-slash' : 'fa-user-check'} text-xs`}></i></button>
                      <button title="Delete" aria-label={`Delete ${u.email}`} onClick={() => remove(u)}
                        className="w-8 h-8 rounded-lg text-gray-400 hover:text-red-300 hover:bg-gray-800"><i className="fa-solid fa-trash text-xs"></i></button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
