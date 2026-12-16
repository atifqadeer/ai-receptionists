import { useEffect, useRef, useState } from 'react';
import { useLocalStorage } from '../hooks/useLocalStorage';
import { useAgentChoicesState, describe } from './AgentPicker';
import { telephonyApi, outboundApi, leadCampaignApi, InboundCall, OutboundCall, LeadCampaign } from '../utils/outboundApi';
import { STATUS_LABEL, STATUS_TEXT } from '../utils/callStatus';
import { tz, dayKey } from '../utils/time';
import { SystemNote, TransferDetails, VoicemailDetails, PreviousConversations, Badge, transferBadge, voicemailBadge } from './CallRecordParts';

// Make Outbound Call > start screen: a phone dial pad. "Call" makes the AI agent
// phone the number over the SIP Account (a real call, logged below with
// its transcript); "Test in browser" talks to the agent with your mic.
// Script: the receptionist (default), or a lead campaign (Settings › Agent ›
// Lead Generation): the call then runs that campaign's script and questions
// and is logged on Outbound Job Calls as a lead of the campaign.

const KEYS: Array<[string, string]> = [
  ['1', ''], ['2', 'ABC'], ['3', 'DEF'],
  ['4', 'GHI'], ['5', 'JKL'], ['6', 'MNO'],
  ['7', 'PQRS'], ['8', 'TUV'], ['9', 'WXYZ'],
  ['*', ''], ['0', '+'], ['#', ''],
];

const LIVE = ['dialing', 'ringing', 'in_progress'];

const STATUS: Record<string, [string, string]> = {
  ...Object.fromEntries(Object.keys(STATUS_LABEL).map((k) => [k, [STATUS_TEXT[k] || 'text-gray-400', STATUS_LABEL[k]]])),
  dialing: ['text-amber-300', 'Dialling…'],
  ringing: ['text-amber-300', 'Ringing…'],
  in_progress: ['text-emerald-300', 'Connected'],
};

const clean = (v: string) => v.replace(/[^\d+*#]/g, '').replace(/(?!^)\+/g, '').slice(0, 20);

function seconds(c: InboundCall) {
  if (!c.answered_at) return 0;
  const end = c.ended_at ? new Date(c.ended_at).getTime() : Date.now();
  return Math.max(0, Math.round((end - new Date(c.answered_at).getTime()) / 1000));
}
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

function when(iso: string) {
  const d = new Date(iso);
  const today = dayKey(new Date()) === dayKey(d);
  return today ? d.toLocaleTimeString([], tz({ hour: '2-digit', minute: '2-digit' })) : d.toLocaleString([], tz({ day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }));
}

export default function DialPad({ agentName, companyName, voice, browserReady, onBrowserCall }: {
  agentName: string;
  companyName: string;
  voice: string;
  browserReady: boolean;
  onBrowserCall: (number: string, name: string) => void;
}) {
  const [number, setNumber] = useState('');
  const [name, setName] = useState('');
  // What the agent says first on dial-pad calls ({name}, {agent}, {company}
  // are filled in). Blank: the backend's default outbound opening.
  const [opening, setOpening] = useLocalStorage('dial-opening', '');
  const [defaultOpening, setDefaultOpening] = useState('');
  // Which Outbound Agent calls: its name, and its live-agent extensions when
  // the person asks for someone ('' = the name from Agent Setup).
  const { agents, error: agentsError } = useAgentChoicesState();
  const [agentId, setAgentId] = useLocalStorage('dial-agent', '');
  // The chosen agent, else the default agent from Agents Setup.
  const pickedAgent = agents?.find((a) => a.id === agentId) ?? agents?.find((a) => a.is_default);
  const caller = pickedAgent?.name || agentName;
  const [editOpening, setEditOpening] = useState(false);
  // Script: '' = the receptionist, else a lead campaign id (only campaigns that are on).
  const [script, setScript] = useLocalStorage('dial-script', '');
  const [postcode, setPostcode] = useState('');
  const [leadCampaigns, setLeadCampaigns] = useState<LeadCampaign[]>([]);
  useEffect(() => { leadCampaignApi.get().then((v) => setLeadCampaigns(v.campaigns)).catch(() => {}); }, []);
  const onCampaigns = leadCampaigns.filter((l) => l.enabled);
  const campaign = onCampaigns.find((l) => l.id === script);
  useEffect(() => { if (script && leadCampaigns.length && !campaign) setScript(''); }, [leadCampaigns]);
  const [leadCall, setLeadCall] = useState<OutboundCall | null>(null);   // the last lead-campaign call from here
  const [calls, setCalls] = useState<InboundCall[]>([]);
  const [sip, setSip] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [, tick] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const holdRef = useRef<{ timer: ReturnType<typeof setTimeout> | null; plus: boolean }>({ timer: null, plus: false });
  const liveEndRef = useRef<HTMLDivElement>(null);

  // SIP Account status, so the Call button says why it can't dial.
  useEffect(() => {
    telephonyApi.get().then((s: any) => {
      const missing: string[] = s.missing || [];
      if (s.provider !== 'sip') setSip({ ok: false, text: 'Real calls go through the SIP / VoIP Account. Choose SIP as the provider in Settings › Calling › SIP / VoIP Account.' });
      else if (missing.length) setSip({ ok: false, text: `SIP Account is missing: ${missing.join(', ')} (Settings › Calling › SIP / VoIP Account).` });
      else setSip({ ok: true, text: `Calls go out from your SIP Account${s.credentials?.sip?.username ? ` (extension ${s.credentials.sip.username})` : ''}.` });
    }).catch(() => setSip({ ok: false, text: 'Backend not reachable (http://localhost:8010). Start it to place real calls.' }));
  }, []);

  // A lead-campaign call, shown in the same live panel as a dial-pad call.
  const leadLive = leadCall && LIVE.includes(leadCall.status) ? ({
    id: leadCall.id, status: leadCall.status, answered_at: leadCall.answered_at || null, ended_at: null,
    caller_number: leadCall.applicant.phone,
    caller_name: `${leadCall.applicant.first_name || ''} ${leadCall.applicant.last_name || ''}`.trim(),
    agent_name: leadCall.agent_name || null, agent_id: leadCall.assigned_agent_id || null, transfer: null,
    transcript: leadCall.transcript.map((m) => ({ role: m.role === 'agent' ? 'agent' : 'caller', text: m.text, interrupted: m.interrupted })),
  } as unknown as InboundCall) : undefined;
  const leadWaiting = !!leadCall && leadCall.status === 'queued' && !leadCall.held_reason;

  // Follow the lead call until it ends.
  useEffect(() => {
    if (!leadCall || !(leadLive || leadWaiting)) return;
    const t = setInterval(() => { outboundApi.getCall(leadCall.id).then(setLeadCall).catch(() => {}); }, 1500);
    return () => clearInterval(t);
  }, [leadCall?.id, !!leadLive, leadWaiting]);

  // Recent dial-pad calls; quicker refresh while one is live.
  // Lead-campaign calls in the list are job calls: hang-up and live state go through outboundApi.
  const dialLive = calls.find((c) => LIVE.includes(c.status) && !c.lead_campaign_id);
  const listedLeadLive = calls.find((c) => LIVE.includes(c.status) && !!c.lead_campaign_id);
  const live = dialLive ?? leadLive ?? listedLeadLive;
  const isLead = !dialLive && !!(leadLive ?? listedLeadLive);
  useEffect(() => {
    let alive = true;
    const poll = () => telephonyApi.dialed().then((r) => { if (alive) setCalls(r.calls); }).catch(() => {});
    poll();
    const t = setInterval(poll, live ? 1500 : 5000);
    return () => { alive = false; clearInterval(t); };
  }, [!!live]);

  useEffect(() => { telephonyApi.dialOpening().then((r) => setDefaultOpening(r.opening)).catch(() => {}); }, []);

  const fill = (t: string) => t.replace(/\{name\}/g, (name.trim().split(/\s+/)[0] || ''))
    .replace(/\{agent\}/g, caller).replace(/\{company\}/g, companyName)
    .replace(/\s{2,}/g, ' ').replace(/\s+([,.!?])/g, '$1').trim();

  // Call timer.
  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [live?.id]);

  useEffect(() => { liveEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }, [live?.transcript.length]);

  const press = (k: string) => { setNumber((n) => clean(n + k)); setError(''); inputRef.current?.focus(); };
  const back = () => setNumber((n) => n.slice(0, -1));

  // Hold 0 for "+".
  const down = (k: string) => {
    if (k !== '0') return;
    holdRef.current.plus = false;
    holdRef.current.timer = setTimeout(() => { holdRef.current.plus = true; press('+'); }, 550);
  };
  const up = (k: string) => {
    if (holdRef.current.timer) clearTimeout(holdRef.current.timer);
    holdRef.current.timer = null;
    if (k === '0' && holdRef.current.plus) return;
    press(k);
  };

  const dial = async (to = number, who = name) => {
    if (!to || busy || live) return;
    setBusy(true);
    setError('');
    try {
      if (campaign) {
        const c = await telephonyApi.dialLead(to, who, postcode, campaign.id, pickedAgent?.id || '');
        setLeadCall(c);
        if (c.status === 'queued' && c.held_reason) setError(`Not dialled yet: ${c.held_reason}`);
        return;
      }
      await telephonyApi.dial(to, who, opening.trim(), pickedAgent?.id || '');
      const r = await telephonyApi.dialed();
      setCalls(r.calls);
    } catch (e: any) {
      setError(e.message || 'Could not place the call');
    } finally {
      setBusy(false);
    }
  };

  // Hang up, then refresh at once: the call may already have ended on the
  // backend (e.g. the ring timeout) a moment before the poll showed it.
  const hangup = () => {
    if (!live) return;
    if (isLead) {
      outboundApi.hangupCall(live.id).catch((e) => setError(e.message))
        .finally(() => outboundApi.getCall(live.id).then(setLeadCall).catch(() => {}));
      return;
    }
    setCalls((cs) => cs.map((c) => (c.id === live.id ? { ...c, status: c.answered_at ? 'completed' : 'cancelled' } : c)));
    telephonyApi.hangup(live.id).catch(() => {}).finally(() =>
      telephonyApi.dialed().then((r) => setCalls(r.calls)).catch(() => {}));
  };

  // Transfer the live call to a live agent: 'next' = the next free extension
  // of the call's agent, an extension id, or 'other' (type an extension / number).
  const [transferTo, setTransferTo] = useState('');
  const [otherTarget, setOtherTarget] = useState('');
  const [transferNote, setTransferNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [transferring, setTransferring] = useState(false);
  const liveAgent = agents?.find((a) => a.id === live?.agent_id);
  useEffect(() => { setTransferTo(''); setOtherTarget(''); setTransferNote(null); }, [live?.id]);
  const transfer = async () => {
    if (!live || !transferTo) return;
    const to = transferTo === 'next' ? {} : transferTo === 'other' ? { target: otherTarget.trim() } : { ext_id: transferTo };
    setTransferring(true);
    try {
      const r = await telephonyApi.transfer(live.id, to);
      setTransferNote({ ok: true, text: `Putting them through to ${r.to}…` });
    } catch (e: any) {
      setTransferNote({ ok: false, text: e.message || 'Could not transfer the call' });
    } finally {
      setTransferring(false);
    }
  };

  const canCall = !!number && !!sip?.ok && !busy && !live;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-6">
      {/* Dial pad */}
      <div data-tour="call-dialpad" className="lg:col-span-2 bg-gray-900 rounded-2xl border border-gray-800 p-6 flex flex-col">
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-base font-semibold text-white flex items-center gap-2">
            <i className="fa-solid fa-grip text-violet-400"></i> Dial pad
          </h3>
          <span className={`text-xs px-2.5 py-1 rounded-full ${sip === null ? 'bg-gray-800 text-gray-400' : sip.ok ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'}`}>
            {sip === null ? 'Checking line…' : sip.ok ? 'SIP line ready' : 'SIP not set up'}
          </span>
        </div>

        <div className="relative mb-2">
          <input
            ref={inputRef}
            value={number}
            onChange={(e) => { setNumber(clean(e.target.value)); setError(''); }}
            onKeyDown={(e) => { if (e.key === 'Enter') dial(); }}
            placeholder="Enter number"
            inputMode="tel"
            autoFocus
            className="w-full bg-transparent text-center text-3xl font-light tracking-wider text-white placeholder-gray-600 placeholder:text-xl placeholder:tracking-normal outline-none py-3 px-10"
          />
          {number && (
            <button onClick={back} onDoubleClick={() => setNumber('')} title="Delete (double-click to clear)"
              className="absolute right-0 top-1/2 -translate-y-1/2 w-10 h-10 rounded-full text-gray-400 hover:text-white hover:bg-gray-800">
              <i className="fa-solid fa-delete-left text-lg"></i>
            </button>
          )}
        </div>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Name (optional)"
          className={`w-full bg-gray-800/60 border border-gray-700/60 rounded-lg px-3 py-2 text-sm text-center text-white placeholder-gray-500 outline-none focus:border-violet-500 ${campaign ? 'mb-2' : 'mb-5'}`}
        />
        {campaign && (
          <input
            value={postcode}
            onChange={(e) => setPostcode(e.target.value.toUpperCase())}
            placeholder="Postcode (optional: the agent confirms it)"
            className="w-full bg-gray-800/60 border border-gray-700/60 rounded-lg px-3 py-2 text-sm text-center text-white placeholder-gray-500 outline-none focus:border-violet-500 mb-5"
          />
        )}

        <div className="grid grid-cols-3 gap-3 mx-auto w-full max-w-[280px]">
          {KEYS.map(([k, sub]) => (
            <button
              key={k}
              onPointerDown={() => down(k)}
              onPointerUp={() => up(k)}
              onPointerLeave={() => { if (holdRef.current.timer) clearTimeout(holdRef.current.timer); holdRef.current.timer = null; }}
              className="aspect-square rounded-full bg-gray-800 hover:bg-gray-700 active:bg-violet-600 active:scale-95 transition-all flex flex-col items-center justify-center select-none border border-gray-700/50"
            >
              <span className="text-2xl text-white leading-none">{k}</span>
              <span className="text-[10px] tracking-[0.2em] text-gray-500 h-3 mt-1">{sub}</span>
            </button>
          ))}
        </div>

        <div className="flex items-center justify-center gap-6 mt-6">
          {live ? (
            <button onClick={hangup} title="Hang up"
              className="w-16 h-16 rounded-full bg-red-500 hover:bg-red-600 text-white shadow-lg shadow-red-500/30 flex items-center justify-center">
              <i className="fa-solid fa-phone-slash text-2xl"></i>
            </button>
          ) : (
            <button onClick={() => dial()} disabled={!canCall} title={sip?.ok ? `${caller} calls this number` : sip?.text}
              className="w-16 h-16 rounded-full bg-emerald-500 hover:bg-emerald-600 text-white shadow-lg shadow-emerald-500/30 flex items-center justify-center disabled:opacity-40 disabled:cursor-not-allowed disabled:shadow-none">
              <i className={`fa-solid ${busy ? 'fa-spinner fa-spin' : 'fa-phone'} text-2xl`}></i>
            </button>
          )}
        </div>
        <p className="text-xs text-gray-500 text-center mt-3">
          {live ? 'A call is in progress' : campaign ? `${caller} calls with the "${campaign.name}" lead script` : `${caller} calls the number and talks to whoever answers`}
        </p>

        {error && <p className="mt-3 text-xs text-red-300 bg-red-500/10 border border-red-500/30 rounded-lg px-3 py-2">{error}</p>}
        {leadWaiting && !live && <p className="mt-3 text-xs text-amber-300"><i className="fa-solid fa-spinner fa-spin mr-1.5"></i>Placing the campaign call…</p>}
        {sip && !sip.ok && <p className="mt-3 text-xs text-amber-300 bg-amber-500/5 border border-amber-500/20 rounded-lg px-3 py-2">{sip.text}</p>}

        <div className="mt-auto pt-5">
          <div className="flex items-center gap-3 text-xs text-gray-600 mb-3"><div className="flex-1 h-px bg-gray-800"></div>or<div className="flex-1 h-px bg-gray-800"></div></div>
          <button data-tour="call-browser" onClick={() => onBrowserCall(number, name)} disabled={!browserReady}
            className="w-full py-2.5 rounded-xl border border-violet-500/40 text-violet-200 text-sm hover:bg-violet-500/10 disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-center gap-2">
            <i className="fa-solid fa-microphone"></i> Test in browser with your microphone
          </button>
        </div>
      </div>

      {/* Right side: live call or agent, then recent calls */}
      <div data-tour="call-side" className="lg:col-span-3 space-y-6">
        {live ? (
          <div className="bg-gray-900 rounded-2xl border border-emerald-500/30 overflow-hidden">
            <div className="p-5 flex items-center gap-4 bg-gradient-to-r from-emerald-600/10 to-teal-600/5 border-b border-gray-800">
              <div className="w-12 h-12 rounded-full bg-emerald-500/20 flex items-center justify-center">
                <i className={`fa-solid fa-phone-volume text-emerald-300 text-xl ${live.status === 'in_progress' ? '' : 'animate-pulse'}`}></i>
              </div>
              <div className="flex-1 min-w-0">
                <p className="text-white font-semibold truncate">{live.caller_name || live.caller_number}
                  {isLead && leadCall && (
                    <span className="ml-2 text-[10px] font-normal px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30 align-middle">
                      Lead: {leadCampaigns.find((l) => l.id === leadCall.lead_campaign_id)?.name || 'campaign'}
                    </span>
                  )}
                </p>
                <p className="text-xs text-gray-400">{live.caller_name ? `${live.caller_number} · ` : ''}<span className={STATUS[live.status]?.[0]}>{STATUS[live.status]?.[1]}</span>{live.status === 'in_progress' && ` · ${mmss(seconds(live))}`}</p>
              </div>
              <button onClick={hangup} className="px-4 py-2 rounded-lg bg-red-500/10 border border-red-500/30 text-red-300 text-sm hover:bg-red-500/20 flex items-center gap-2">
                <i className="fa-solid fa-phone-slash"></i> Hang up
              </button>
            </div>
            {live.status === 'in_progress' && agents && !isLead ? (
              <div className="px-5 py-3 border-b border-gray-800 bg-gray-900/60 space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-gray-400"><i className="fa-solid fa-right-left text-violet-300 mr-1.5"></i>Transfer to live agent</span>
                  <select value={transferTo} onChange={(e) => setTransferTo(e.target.value)} disabled={transferring || !!live.transfer}
                    className="bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-white focus:border-violet-500 outline-none max-w-xs">
                    <option value="">Choose who…</option>
                    {liveAgent && liveAgent.extensions > 0 && (
                      <option value="next">Next free extension of {liveAgent.name} ({liveAgent.free_extensions} free)</option>
                    )}
                    {(agents || []).filter((a) => a.extension_list.length > 0).map((a) => (
                      <optgroup key={a.id} label={a.name}>
                        {a.extension_list.map((e) => (
                          <option key={e.id} value={e.id}>{e.label} ({e.target}){e.unavailable ? ` · ${e.unavailable}` : ''}</option>
                        ))}
                      </optgroup>
                    ))}
                    <option value="other">Another extension or number…</option>
                  </select>
                  {transferTo === 'other' && (
                    <input value={otherTarget} onChange={(e) => setOtherTarget(e.target.value)} placeholder="e.g. 205"
                      className="bg-gray-800 border border-gray-700 rounded-lg px-2.5 py-1.5 text-sm text-white w-32 focus:border-violet-500 outline-none" />
                  )}
                  <button onClick={transfer} disabled={!transferTo || transferring || !!live.transfer || (transferTo === 'other' && !otherTarget.trim())}
                    className="px-3 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-sm disabled:opacity-40">
                    <i className={`fa-solid ${transferring ? 'fa-spinner fa-spin' : 'fa-phone-flip'} mr-1.5`}></i>Transfer
                  </button>
                </div>
                <p className="text-xs text-gray-500">
                  {live.agent_name || agentName} tells them they're being put through. If that line is busy or doesn't answer, the agent's other extensions are tried;
                  if all are busy, {live.agent_name || agentName} offers a callback.
                </p>
                {transferNote && <p className={`text-xs ${transferNote.ok ? 'text-emerald-300' : 'text-red-300'}`}>{transferNote.text}</p>}
              </div>
            ) : null}
            <div className="p-5 space-y-3 max-h-[420px] overflow-y-auto">
              {live.transcript.length === 0 && (
                <p className="text-sm text-gray-500 text-center py-6">{live.status === 'in_progress' ? `${live.agent_name || agentName} is about to speak…` : 'Waiting for the call to be answered…'}</p>
              )}
              {live.transcript.map((m, i) => m.role === 'system' ? <SystemNote key={i} text={m.text} /> : (
                <div key={i} className={`flex ${m.role === 'agent' ? 'justify-start' : 'justify-end'}`}>
                  <div className={`max-w-[80%] px-4 py-2.5 rounded-2xl text-sm ${m.role === 'agent' ? 'bg-gray-800 border border-gray-700 text-white rounded-bl-md' : 'bg-violet-600 text-white rounded-br-md'}`}>
                    <p className="text-[10px] uppercase tracking-wide opacity-60 mb-0.5">{m.role === 'agent' ? (live.agent_name || agentName) : 'Them'}</p>
                    {m.text}
                    {m.unclear && <span className="opacity-60"> (unclear)</span>}
                    {m.interrupted && <span className="opacity-60"> (interrupted)</span>}
                  </div>
                </div>
              ))}
              <div ref={liveEndRef} />
            </div>
            {(live.transfer || live.voicemail) && (
              <div className="px-5 pb-4 space-y-2">
                <TransferDetails t={live.transfer} />
                <VoicemailDetails v={live.voicemail} />
              </div>
            )}
          </div>
        ) : (
          <div className="bg-gradient-to-br from-violet-600/10 to-indigo-600/10 rounded-2xl border border-violet-500/30 p-6 flex items-center gap-5">
            <div className="w-16 h-16 rounded-2xl bg-gradient-to-br from-violet-500 to-indigo-600 flex items-center justify-center flex-shrink-0">
              <i className="fa-solid fa-robot text-white text-2xl"></i>
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-lg font-bold text-white">{caller}</p>
              <p className="text-sm text-gray-300">{companyName} · {voice}</p>
              <p className="text-xs text-gray-400 mt-1">
                Type or tap a number, then press the green button. The agent greets them and answers from your knowledge base.
                {pickedAgent && pickedAgent.extensions > 0 && ` If they say they're interested (when that's switched on for ${pickedAgent.name}) or ask to speak to someone, they are put through to ${pickedAgent.name}'s extensions.`}
              </p>
            </div>
          </div>
        )}

        {live ? (
          <PreviousConversations number={live.caller_number} exclude={live.id} title="Previous conversations with this number" />
        ) : (
          <PreviousConversations number={number} title="Before you call: previous conversations" />
        )}

        {!live && (
          <div data-tour="call-agents" className="bg-gray-900 rounded-2xl border border-gray-800 p-5">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-sm font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-users text-violet-400"></i> Choose the agent</h3>
              <span className="text-xs text-gray-500">Create agents in Settings › Agent › Agents Setup</span>
            </div>
            {agents === null && !agentsError && (
              <p className="text-sm text-gray-500"><i className="fa-solid fa-spinner fa-spin mr-2"></i>Loading your agents…</p>
            )}
            {agentsError && (
              <p className="text-sm text-amber-300 mb-3">
                <i className="fa-solid fa-triangle-exclamation mr-1.5"></i>Your agents couldn't be loaded ({agentsError}).
                If you've just updated the app, restart the backend (start-app.bat).
              </p>
            )}
            {agents !== null && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {agents.map((a) => ({ id: a.id, name: a.name, note: describe(a), off: !!a.unavailable, sub: a.is_default ? 'Default' : '' })).map((a) => {
                  const on = pickedAgent?.id === a.id;
                  return (
                    <button key={a.id || 'default'} type="button" onClick={() => setAgentId(a.id)} aria-pressed={on}
                      title={a.off ? `${a.name} ${a.note}` : `${a.name} makes the call`}
                      className={`flex items-center gap-3 p-3 rounded-xl border text-left transition-all ${on
                        ? 'border-violet-500 bg-violet-600/15 ring-1 ring-violet-500/40'
                        : 'border-gray-700 bg-gray-800/40 hover:border-gray-600'}`}>
                      <div className={`w-10 h-10 rounded-full flex items-center justify-center font-semibold shrink-0 ${on ? 'bg-violet-500 text-white' : 'bg-violet-500/15 text-violet-300'}`}>
                        {(a.name || '?').charAt(0).toUpperCase()}
                      </div>
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium text-white truncate">{a.name}{a.sub && <span className="text-xs text-gray-500 font-normal"> · {a.sub}</span>}</p>
                        <p className={`text-xs truncate ${a.off ? 'text-amber-300' : 'text-gray-400'}`}>{a.note}</p>
                      </div>
                      {on && <i className="fa-solid fa-circle-check text-violet-300"></i>}
                    </button>
                  );
                })}
              </div>
            )}
            {agents !== null && agents.length === 0 && !agentsError && (
              <p className="text-xs text-gray-500 mt-3">
                No agents yet. Restart the backend: it creates the default agent, and agents you add in Settings › Agent › Agents Setup appear here.
              </p>
            )}
          </div>
        )}

        {!live && leadCall && !LIVE.includes(leadCall.status) && !leadWaiting && (
          <div className="bg-gray-900 rounded-2xl border border-sky-500/30 p-4 text-sm flex items-start gap-3">
            <i className="fa-solid fa-bullseye text-sky-300 mt-0.5"></i>
            <div className="flex-1 min-w-0">
              <p className="text-white">
                Last campaign call: {`${leadCall.applicant.first_name || ''} ${leadCall.applicant.last_name || ''}`.trim() || leadCall.applicant.phone}
                {' · '}<span className="text-gray-300">{leadCall.outcome ? leadCall.outcome.replace(/_/g, ' ') : leadCall.status.replace(/_/g, ' ')}</span>
              </p>
              <p className="text-xs text-gray-500 mt-0.5">The transcript, screening answers and any follow-up are on Outbound Job Calls.</p>
            </div>
            <button onClick={() => setLeadCall(null)} className="text-gray-500 hover:text-gray-300" title="Dismiss"><i className="fa-solid fa-xmark"></i></button>
          </div>
        )}

        {!live && (
          <div className="bg-gray-900 rounded-2xl border border-gray-800 p-5">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-sm font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-scroll text-violet-400"></i> Script</h3>
              <span className="text-xs text-gray-500">Lead campaigns: Settings › Agent › Lead Generation</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {[{ id: '', title: 'Receptionist', note: 'Greets them and answers from your knowledge base' },
                ...onCampaigns.map((l) => ({ id: l.id, title: l.name, note: `Lead campaign · ${l.role} · ${l.questions.filter((q) => q.enabled).length} questions` }))].map((o) => {
                const on = (campaign?.id || '') === o.id;
                return (
                  <button key={o.id || 'reception'} type="button" onClick={() => setScript(o.id)} aria-pressed={on}
                    className={`p-3 rounded-xl border text-left transition-all ${on ? 'border-violet-500 bg-violet-600/15 ring-1 ring-violet-500/40' : 'border-gray-700 bg-gray-800/40 hover:border-gray-600'}`}>
                    <p className="text-sm font-medium text-white truncate">
                      <i className={`fa-solid ${o.id ? 'fa-bullseye' : 'fa-headset'} mr-2 ${on ? 'text-violet-300' : 'text-gray-500'}`}></i>{o.title}
                    </p>
                    <p className="text-xs text-gray-400 truncate mt-0.5">{o.note}</p>
                  </button>
                );
              })}
            </div>
            {leadCampaigns.length > 0 && onCampaigns.length === 0 && (
              <p className="text-xs text-amber-300 mt-2">All lead campaigns are switched off.</p>
            )}
            {campaign && (
              <p className="text-xs text-gray-500 mt-3">
                Opening: <span className="italic text-gray-300">“{fill(campaign.opening.replace(/\{postcode\}/g, postcode || 'your postcode'))}”</span>
                <br />The call follows the campaign's script and questions, is logged on Outbound Job Calls, and Call Rules apply.
              </p>
            )}
          </div>
        )}

        {!live && !campaign && (
          <div className="bg-gray-900 rounded-2xl border border-gray-800 p-5">
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-sm font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-comment-dots text-violet-400"></i> Opening message</h3>
              <div className="flex items-center gap-3 text-xs">
                {opening && <button onClick={() => setOpening('')} className="text-gray-500 hover:text-gray-300">Use default</button>}
                <button onClick={() => { if (!editOpening && !opening) setOpening(defaultOpening); setEditOpening(!editOpening); }} className="text-violet-300 hover:text-violet-200">
                  {editOpening ? 'Done' : 'Edit'}
                </button>
              </div>
            </div>
            {editOpening ? (
              <>
                <textarea value={opening} onChange={(e) => setOpening(e.target.value)} rows={3} maxLength={600}
                  className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-white outline-none focus:border-violet-500" />
                <p className="text-xs text-gray-500 mt-1">{'{name}'} = first name from the Name field, {'{agent}'} = {caller}, {'{company}'} = {companyName}. End with a question they can answer.</p>
              </>
            ) : (
              <p className="text-sm text-gray-300 italic">“{fill(opening || defaultOpening || '…')}”</p>
            )}
            <p className="text-xs text-gray-500 mt-2">What {caller} says first on calls from the dial pad. Inbound calls keep the greeting from Settings › Agent.</p>
          </div>
        )}

        <div className="bg-gray-900 rounded-2xl border border-gray-800">
          <div className="px-5 py-4 border-b border-gray-800 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-white flex items-center gap-2"><i className="fa-solid fa-clock-rotate-left text-violet-400"></i> Recent calls</h3>
            {calls.length > 0 && !live && (
              <button onClick={() => telephonyApi.clearDialed().then(() => setCalls([]))} className="text-xs text-gray-500 hover:text-gray-300">Clear</button>
            )}
          </div>
          {calls.length === 0 ? (
            <p className="text-sm text-gray-500 text-center py-10">No calls yet. Calls you place from the dial pad, and browser test calls, appear here with their transcript.</p>
          ) : (
            <div className="divide-y divide-gray-800 max-h-[460px] overflow-y-auto">
              {calls.map((c) => {
                const [cls, base] = STATUS[c.status] || ['text-gray-400', c.status];
                const label = c.status === 'no_answer' && c.reason ? c.reason : base;
                return (
                  <div key={c.id}>
                    <div className="px-5 py-3 flex items-center gap-3 hover:bg-gray-800/40 cursor-pointer" onClick={() => setOpen(open === c.id ? null : c.id)}>
                      <div className="w-9 h-9 rounded-full bg-gray-800 flex items-center justify-center flex-shrink-0">
                        <i className={`fa-solid ${c.status === 'failed' ? 'fa-phone-slash text-red-400' : c.status === 'no_answer' ? 'fa-phone-slash text-orange-400' : c.status === 'dnc' ? 'fa-ban text-red-400' : c.status === 'hung_up' ? 'fa-phone-slash text-rose-400' : c.status === 'not_interested' ? 'fa-thumbs-down text-slate-300' : 'fa-arrow-up-right text-emerald-400'} text-sm`}></i>
                      </div>
                      <div className="flex-1 min-w-0">
                        <p className="text-sm text-white truncate">{c.caller_name || c.caller_number || 'No number'}
                          {c.lead_campaign_id && (
                            <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30 align-middle">
                              <i className="fa-solid fa-bullseye mr-1"></i>Lead: {leadCampaigns.find((l) => l.id === c.lead_campaign_id)?.name || 'campaign'}
                            </span>
                          )}
                          {c.channel === 'browser' && (
                            <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-300 border border-violet-500/30 align-middle">
                              <i className="fa-solid fa-microphone mr-1"></i>Browser test
                            </span>
                          )}
                        </p>
                        <p className="text-xs text-gray-500">{c.caller_name && `${c.caller_number} · `}{when(c.started_at)}</p>
                        {(c.transfer || c.voicemail?.detected) && (
                          <div className="flex gap-1.5 mt-1 flex-wrap"><Badge b={transferBadge(c.transfer)} /><Badge b={voicemailBadge(c.voicemail)} /></div>
                        )}
                      </div>
                      <div className="text-right">
                        <p className={`text-xs ${cls}`}>{label}</p>
                        {c.answered_at && <p className="text-xs text-gray-500">{mmss(seconds(c))}</p>}
                      </div>
                      <button onClick={(e) => { e.stopPropagation(); setNumber(c.caller_number); setName(c.caller_name || ''); dial(c.caller_number, c.caller_name || ''); }}
                        disabled={!sip?.ok || !!live || busy || !c.caller_number} title="Call again"
                        className="w-9 h-9 rounded-full text-emerald-400 hover:bg-emerald-500/10 disabled:opacity-30 disabled:hover:bg-transparent">
                        <i className="fa-solid fa-phone text-sm"></i>
                      </button>
                    </div>
                    {open === c.id && (
                      <div className="px-5 pb-4 pl-[4.25rem] space-y-1.5 text-xs">
                        {c.error && <p className="text-red-300">{c.error}</p>}
                        <TransferDetails t={c.transfer} />
                        <VoicemailDetails v={c.voicemail} />
                        {c.message && <p className="text-gray-300"><strong>Message for the team:</strong> {c.message}</p>}
                        {c.transcript.length === 0 && !c.error && <p className="text-gray-500">No conversation.</p>}
                        {c.transcript.map((m, i) => m.role === 'system' ? <SystemNote key={i} text={m.text} /> : (
                          <p key={i} className={m.role === 'agent' ? 'text-violet-200' : 'text-gray-200'}>
                            <strong>{m.role === 'agent' ? (c.agent_name || agentName) : 'Them'}:</strong> {m.text}
                          </p>
                        ))}
                        {c.lead_campaign_id && <p className="text-gray-500">Screening answers and follow-up: Outbound Job Calls.</p>}
                        {c.answered_at && c.channel !== 'browser' && !c.lead_campaign_id && (
                          <a href={telephonyApi.inboundRecordingUrl(c.id)} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-violet-300 hover:text-violet-200 mt-1">
                            <i className="fa-solid fa-download"></i> Recording (WAV)
                          </a>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
