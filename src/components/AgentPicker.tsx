import { useEffect, useState } from 'react';
import { agentsApi, AgentChoice } from '../utils/outboundApi';

// Choose which Outbound Agent (Settings › Agent › Agents Setup) makes
// a call: used on Make Outbound Call (the dial pad) and Outbound Job Calls.
// value "" is the page's default (`defaultLabel`): the agents taking turns
// on job calls, the Agent Setup name on the dial pad.

/** The agents to choose from, and why they couldn't be loaded (if so). */
export function useAgentChoicesState() {
  const [agents, setAgents] = useState<AgentChoice[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    const load = () => agentsApi.choices()
      .then((r) => { if (alive) { setAgents(r.agents); setError(''); } })
      .catch((e) => { if (alive) { setAgents((prev) => prev ?? []); setError(e?.message || 'Could not load the agents'); } });
    load();
    const t = setInterval(load, 30000);          // availability changes with the hours and limits
    return () => { alive = false; clearInterval(t); };
  }, []);
  return { agents, error };
}

export function useAgentChoices() {
  return useAgentChoicesState().agents;
}

export function describe(a: AgentChoice): string {
  if (a.unavailable) return `can't call now: ${a.unavailable}`;
  if (!a.extensions) return 'no live-agent transfer';
  return `${a.free_extensions} of ${a.extensions} extension${a.extensions > 1 ? 's' : ''} free`;
}

export default function AgentPicker({ value, onChange, defaultLabel, agents }: {
  value: string;
  onChange: (id: string) => void;
  defaultLabel: string;
  agents: AgentChoice[] | null;
}) {
  if (!agents) return null;
  if (agents.length === 0) {
    return (
      <span className="text-xs text-gray-500" title="Add agents in Settings › Agent › Agents Setup">
        <i className="fa-solid fa-headset mr-1"></i>Agent: {defaultLabel}
      </span>
    );
  }
  const chosen = agents.find((a) => a.id === value);
  return (
    <label className="flex items-center gap-2 text-xs text-gray-400">
      <i className="fa-solid fa-user-tie text-violet-300"></i>Agent
      <select value={chosen ? value : ''} onChange={(e) => onChange(e.target.value)}
        className="bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-white focus:border-violet-500 outline-none">
        <option value="">{defaultLabel}</option>
        {agents.map((a) => (
          <option key={a.id} value={a.id}>{a.name}{a.unavailable ? ' (unavailable)' : ''}</option>
        ))}
      </select>
      {chosen && (
        <span className={chosen.unavailable ? 'text-amber-300' : 'text-gray-500'}>{describe(chosen)}</span>
      )}
    </label>
  );
}
