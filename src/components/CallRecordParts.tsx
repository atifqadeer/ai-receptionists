import { useEffect, useState } from 'react';
import { telephonyApi, PreviousCall, TransferRecord, VoicemailRecord } from '../utils/outboundApi';
import { STATUS_LABEL, STATUS_TEXT } from '../utils/callStatus';
import { tz } from '../utils/time';

// Pieces of a call record shared by the call lists: what happened on the line
// (system lines in a transcript), a live-agent transfer and its attempts, an
// answering machine, and the earlier conversations with the same number.

const ATTEMPT: Record<string, string> = {
  answered: 'answered', busy: 'busy', no_answer: 'no answer', declined: 'declined',
  caller_hung_up: 'caller hung up', failed: 'failed',
};

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
const at = (iso?: string | null) => iso ? new Date(iso).toLocaleString([], tz({ day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })) : '';
const time = (iso?: string | null) => iso ? new Date(iso).toLocaleTimeString([], tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' })) : '';

/** A line in a transcript that is not speech ("Transferring to Reception..."). */
export function SystemNote({ text }: { text: string }) {
  return (
    <div className="flex justify-center">
      <p className="text-[11px] text-gray-400 bg-gray-800/60 border border-gray-700/60 rounded-full px-3 py-1 text-center max-w-[90%]">
        <i className="fa-solid fa-circle-info text-gray-500 mr-1.5"></i>{text}
      </p>
    </div>
  );
}

/** A short badge for a call list: the transfer's end result. */
export function transferBadge(t?: TransferRecord | null): { text: string; cls: string } | null {
  if (!t) return null;
  if (t.status === 'transferred') return { text: `Transferred${t.label ? ` to ${t.label}` : ''}`, cls: 'bg-emerald-500/15 text-emerald-300' };
  if (t.status === 'transferring' || t.status === 'requested') return { text: 'Transferring…', cls: 'bg-amber-500/15 text-amber-300' };
  const fell = t.resumed_by_ai ? ' · AI resumed' : '';
  if (t.status === 'callback') return { text: `Transfer failed${fell} · callback`, cls: 'bg-orange-500/15 text-orange-300' };
  if (t.status === 'message') return { text: `Transfer failed${fell} · message`, cls: 'bg-orange-500/15 text-orange-300' };
  if (t.status === 'callback_declined') return { text: `Transfer failed${fell}`, cls: 'bg-red-500/15 text-red-300' };
  return { text: 'Transfer failed', cls: 'bg-red-500/15 text-red-300' };
}

export function voicemailBadge(v?: VoicemailRecord | null): { text: string; cls: string } | null {
  if (!v || !v.detected) return null;
  if (v.left && v.completed !== false) return { text: 'Voicemail left', cls: 'bg-sky-500/15 text-sky-300' };
  if (v.left) return { text: 'Voicemail cut off', cls: 'bg-amber-500/15 text-amber-300' };
  return { text: 'Answering machine', cls: 'bg-gray-700 text-gray-300' };
}

export function Badge({ b }: { b: { text: string; cls: string } | null }) {
  return b ? <span className={`text-[10px] px-2 py-0.5 rounded-full whitespace-nowrap ${b.cls}`}>{b.text}</span> : null;
}

/** The transfer's details: from which agent, each extension rung and why it failed, how it ended. */
export function TransferDetails({ t }: { t?: TransferRecord | null }) {
  if (!t) return null;
  const b = transferBadge(t);
  return (
    <div className="rounded-xl border border-gray-800 bg-gray-900/60 p-3 text-xs space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-gray-200"><i className="fa-solid fa-right-left text-violet-300 mr-1.5"></i>Live-agent transfer</span>
        <Badge b={b} />
      </div>
      <p className="text-gray-400">
        {t.from_agent && <>From {t.from_agent}. </>}
        {(t.started_at || t.at) && <>Started {at(t.started_at || t.at)}. </>}
        {t.status === 'transferred' && t.label && <>Connected to {t.label}{t.target ? ` (${t.target})` : ''}.</>}
      </p>
      {(t.attempts?.length ?? 0) > 0 && (
        <ul className="space-y-0.5">
          {t.attempts!.map((a, i) => (
            <li key={i} className="flex gap-2 text-gray-300">
              <span className="text-gray-500 tabular-nums">{time(a.at)}</span>
              <span>{a.to}{a.target ? ` (${a.target})` : ''}:</span>
              <span className={a.result === 'answered' ? 'text-emerald-300' : 'text-orange-300'}>{ATTEMPT[a.result] || a.result}</span>
              {a.result !== 'answered' && a.reason && <span className="text-gray-500 truncate">{a.reason}</span>}
            </li>
          ))}
        </ul>
      )}
      {t.status !== 'transferred' && (t.failure_reason || t.reason) && <p className="text-gray-400">Why: {t.failure_reason || t.reason}</p>}
      {t.resumed_by_ai && <p className="text-gray-400">The AI agent took the caller back and {t.status === 'callback' ? `booked a callback${t.when ? ` for ${t.when}` : ''}` : t.status === 'message' ? 'took a message' : 'offered a callback (declined)'}.</p>}
      {t.caller_hung_up && <p className="text-gray-400">The caller hung up while waiting.</p>}
    </div>
  );
}

export function VoicemailDetails({ v }: { v?: VoicemailRecord | null }) {
  if (!v || !v.detected) return null;
  return (
    <div className="rounded-xl border border-gray-800 bg-gray-900/60 p-3 text-xs space-y-1">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-gray-200"><i className="fa-solid fa-voicemail text-sky-300 mr-1.5"></i>Answering machine</span>
        <Badge b={voicemailBadge(v)} />
      </div>
      <p className="text-gray-400">
        Detected by {v.detected_by || 'the agent'}{v.at ? `, ${at(v.at)}` : ''}.
        {v.recording_started_by && <> Message started after {v.recording_started_by === 'beep' ? 'the beep' : v.recording_started_by === 'silence' ? 'the greeting (no beep heard)' : v.recording_started_by.replace(/_/g, ' ')}.</>}
      </p>
      {v.message && <p className="text-gray-300">“{v.message}”</p>}
      {(v.skipped || v.note) && <p className="text-amber-300">{v.skipped || v.note}</p>}
    </div>
  );
}

/** Earlier calls with this number: summary first, transcript on click. Shown next to a live call and on the dial pad. */
export function PreviousConversations({ number, exclude = '', title = 'Previous conversations' }: { number: string; exclude?: string; title?: string }) {
  const [calls, setCalls] = useState<PreviousCall[] | null>(null);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const digits = number.replace(/\D/g, '');

  useEffect(() => {
    if (digits.length < 3) { setCalls(null); return; }
    let alive = true;
    const t = setTimeout(() => {
      telephonyApi.history(number, exclude)
        .then((r) => { if (alive) { setCalls(r.calls); setError(''); } })
        .catch((e) => { if (alive) setError(e?.message || 'Could not load the history'); });
    }, 400);
    return () => { alive = false; clearTimeout(t); };
  }, [digits, exclude]);

  if (digits.length < 3) return null;
  return (
    <div className="bg-gray-900 rounded-2xl border border-gray-800">
      <div className="px-4 py-3 border-b border-gray-800 flex items-center justify-between">
        <h3 className="text-sm font-semibold text-white"><i className="fa-solid fa-clock-rotate-left text-violet-400 mr-2"></i>{title}</h3>
        <span className="text-xs text-gray-500">{calls === null && !error ? 'Loading…' : `${calls?.length ?? 0} with ${number}`}</span>
      </div>
      {error && <p className="px-4 py-3 text-xs text-red-300">{error}</p>}
      {calls && calls.length === 0 && <p className="px-4 py-3 text-xs text-gray-500">No earlier calls with this number.</p>}
      <div className="divide-y divide-gray-800 max-h-[360px] overflow-y-auto">
        {(calls || []).map((c) => (
          <div key={c.id} className="px-4 py-2.5">
            <button onClick={() => setOpen(open === c.id ? null : c.id)} className="w-full text-left">
              <div className="flex items-center gap-2 flex-wrap text-xs">
                <i className={`fa-solid ${c.direction === 'inbound' ? 'fa-arrow-down text-emerald-400' : 'fa-arrow-up-right text-violet-400'}`}></i>
                <span className="text-gray-300">{at(c.started_at)}</span>
                <span className="text-gray-500">{c.direction === 'inbound' ? 'Incoming' : 'Outgoing'} · {c.source}</span>
                {c.agent_name && <span className="text-gray-400">· {c.agent_name}</span>}
                {c.duration > 0 && <span className="text-gray-500 tabular-nums">· {mmss(c.duration)}</span>}
                <span className={`${STATUS_TEXT[c.status] || 'text-gray-400'}`}>· {STATUS_LABEL[c.status] || c.status.replace(/_/g, ' ')}</span>
                <Badge b={transferBadge(c.transfer)} />
                <Badge b={voicemailBadge(c.voicemail)} />
                <i className={`fa-solid fa-chevron-${open === c.id ? 'up' : 'down'} text-gray-600 ml-auto`}></i>
              </div>
              <p className="text-xs text-gray-400 mt-1">{c.summary}</p>
            </button>
            {open === c.id && (
              <div className="mt-2 space-y-1.5">
                <TransferDetails t={c.transfer} />
                <VoicemailDetails v={c.voicemail} />
                {c.message && <p className="text-xs text-gray-300"><strong>Message:</strong> {c.message}</p>}
                {c.transcript.length === 0 && <p className="text-xs text-gray-500">No conversation recorded.</p>}
                {c.transcript.map((m, i) => m.role === 'system' ? <SystemNote key={i} text={m.text} /> : (
                  <p key={i} className={`text-xs ${m.role === 'agent' ? 'text-violet-200' : 'text-gray-200'}`}>
                    <strong>{m.role === 'agent' ? (c.agent_name || 'Agent') : 'Them'}:</strong> {m.text}
                  </p>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
