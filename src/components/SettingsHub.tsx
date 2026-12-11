import SetupForm from './SetupForm';
import Settings from './Settings';
import CallRules from './CallRules';
import LanguageSettings from './LanguageSettings';
import OutboundAgents from './OutboundAgents';
import LeadCampaignSettings from './LeadCampaignSettings';
import { useLocalStorage } from '../hooks/useLocalStorage';

// One Settings page for everything: system settings, the agent (voice,
// agents, referral offer, voicemail, scripts, knowledge), calling (SIP
// account, inbound, outbound, call voice), webhooks and guardrails (call
// rules). Each group has its own tabs; the forms underneath are the same
// components as before, so what is saved, and where, is unchanged.

type Tab = { id: string; label: string; icon: string; note?: string };
type Group = { id: string; label: string; icon: string; desc: string; saveNote: string; tabs: Tab[] };

const GROUPS: Group[] = [
  {
    id: 'system', label: 'System', icon: 'fa-sliders', desc: 'Company, language & AI model',
    saveNote: 'General and AI Model save with their own buttons.',
    tabs: [
      { id: 'general', label: 'General', icon: 'fa-cog' },
      { id: 'ai', label: 'AI Model', icon: 'fa-brain' },
    ],
  },
  {
    id: 'agent', label: 'Agent', icon: 'fa-robot', desc: 'Voice, agents, scripts & knowledge',
    saveNote: 'Saved with Save Configuration and sent to the backend agent.',
    tabs: [
      { id: 'identity', label: 'Voice', icon: 'fa-microphone' },
      { id: 'agents', label: 'Agents Setup', icon: 'fa-users', note: 'Saved with Save agents.' },
      { id: 'referral', label: 'Referral Offer', icon: 'fa-gift', note: 'Saved with Save referral offer.' },
      { id: 'voicemail', label: 'Voicemail', icon: 'fa-voicemail', note: 'Saved with Save voicemail.' },
      { id: 'behavior', label: 'Scripts', icon: 'fa-comments', note: 'Scripts: Save Configuration. Screening questions: their own Save button.' },
      { id: 'leads', label: 'Lead Generation', icon: 'fa-bullseye', note: 'On/off switches save at once; scripts with Save campaigns.' },
      { id: 'knowledge', label: 'Knowledge Base', icon: 'fa-book' },
      { id: 'languages', label: 'Languages', icon: 'fa-language' },
    ],
  },
  {
    id: 'calling', label: 'Calling', icon: 'fa-phone-volume', desc: 'SIP account, inbound & outbound',
    saveNote: 'Saved with Save VoIP Settings to the backend.',
    tabs: [
      { id: 'provider', label: 'SIP / VoIP Account', icon: 'fa-server' },
      { id: 'inbound', label: 'Inbound Calls', icon: 'fa-headset' },
      { id: 'rules', label: 'Outbound Calling', icon: 'fa-clock' },
      { id: 'callparams', label: 'Call Parameters', icon: 'fa-sliders', note: 'Saved with Save Configuration. The longest call is set in GuardRails › Call Rules.' },
    ],
  },
  {
    id: 'webhooks', label: 'Webhooks', icon: 'fa-link', desc: 'Portal fetch & status APIs',
    saveNote: 'Saved with Save VoIP Settings to the backend.',
    tabs: [{ id: 'webhooks', label: 'Portal APIs', icon: 'fa-arrow-right-arrow-left' }],
  },
  {
    id: 'automation', label: 'GuardRails', icon: 'fa-shield-halved', desc: 'Call rules & safeguards',
    saveNote: 'Call Rules save to the backend with their own button.',
    tabs: [{ id: 'calls', label: 'Call Rules', icon: 'fa-scale-balanced' }],
  },
];

// Tabs drawn by the Agents Setup component (they save on their own).
const AGENT_TABS = ['agents', 'referral', 'voicemail', 'leads'];

export default function SettingsHub() {
  const [groupId, setGroupId] = useLocalStorage('settings-hub-group', 'system');
  // The last tab opened in each group, so switching groups and back
  // returns to where you were.
  const [tabByGroup, setTabByGroup] = useLocalStorage<Record<string, string>>('settings-hub-tabs', {});

  const group = GROUPS.find((g) => g.id === groupId) ?? GROUPS[0];
  // Agents Setup lives under Agent, Outbound Calling under Calling
  // (a tab remembered from where they used to be opens in its new place).
  const saved = group.id === 'agent' && tabByGroup[group.id] === 'rules' ? 'agents'
    : group.id === 'calling' && tabByGroup[group.id] === 'agents' ? 'rules' : tabByGroup[group.id];
  const tab = group.tabs.find((t) => t.id === saved) ?? group.tabs[0];
  const selectTab = (id: string) => setTabByGroup({ ...tabByGroup, [group.id]: id });
  const agentTab = group.id === 'agent' && AGENT_TABS.includes(tab.id);

  return (
    <div className="space-y-6">
      {/* Group tabs */}
      <div data-tour="set-groups" role="tablist" aria-label="Settings groups" className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
        {GROUPS.map((g) => {
          const active = g.id === group.id;
          return (
            <button
              key={g.id}
              role="tab"
              aria-selected={active}
              onClick={() => setGroupId(g.id)}
              className={`group relative text-left rounded-xl border p-4 transition-all overflow-hidden ${
                active
                  ? 'border-violet-500/50 bg-gradient-to-br from-violet-600/20 via-indigo-600/10 to-transparent shadow-lg shadow-violet-900/20'
                  : 'border-gray-800 bg-gray-900 hover:border-gray-700 hover:bg-gray-900/70'
              }`}
            >
              <div className="flex items-center gap-3">
                <div className={`w-10 h-10 rounded-lg flex items-center justify-center shrink-0 transition-all ${
                  active
                    ? 'bg-gradient-to-br from-violet-500 to-indigo-600 text-white'
                    : 'bg-gray-800 text-gray-400 group-hover:text-gray-200'
                }`}>
                  <i className={`fa-solid ${g.icon}`}></i>
                </div>
                <div className="min-w-0">
                  <p className={`text-sm font-semibold ${active ? 'text-white' : 'text-gray-300'}`}>{g.label}</p>
                  <p className="text-xs text-gray-500 truncate">{g.desc}</p>
                </div>
              </div>
              {active && <span className="absolute left-0 right-0 bottom-0 h-0.5 bg-gradient-to-r from-violet-500 to-indigo-500"></span>}
            </button>
          );
        })}
      </div>

      {/* Sub-tabs */}
      <div className="flex flex-col md:flex-row md:items-end md:justify-between gap-2 border-b border-gray-800">
        <div data-tour="set-tabs" role="tablist" aria-label={`${group.label} settings`} className="flex gap-1 overflow-x-auto -mb-px">
          {group.tabs.map((t) => {
            const active = t.id === tab.id;
            return (
              <button
                key={t.id}
                role="tab"
                aria-selected={active}
                onClick={() => selectTab(t.id)}
                className={`flex items-center gap-2 px-4 py-2.5 text-sm font-medium whitespace-nowrap border-b-2 transition-all ${
                  active
                    ? 'border-violet-500 text-violet-300'
                    : 'border-transparent text-gray-400 hover:text-gray-200 hover:border-gray-600'
                }`}
              >
                <i className={`fa-solid ${t.icon} text-xs`}></i>
                {t.label}
              </button>
            );
          })}
        </div>
        <p data-tour="set-save" className="text-xs text-gray-500 pb-2.5 flex items-center gap-1.5 shrink-0">
          <i className="fa-solid fa-circle-info"></i>
          {tab.note ?? group.saveNote}
        </p>
      </div>

      {/* Content. Agent and Calling share one form instance (it holds the
          VoIP settings across tabs), so edits survive switching tabs. */}
      <div data-tour="set-content" key={group.id === 'calling' ? 'agent' : group.id}>
        {/* Agents Setup, Referral Offer and Voicemail save on their own; the shared form stays mounted (hidden) so its edits survive. */}
        {(group.id === 'agent' || group.id === 'calling' || group.id === 'webhooks') && tab.id !== 'languages' && (
          <div className={agentTab ? 'hidden' : ''}><SetupForm section={agentTab ? 'identity' : tab.id} /></div>
        )}
        {group.id === 'agent' && tab.id === 'agents' && <OutboundAgents key="agents" />}
        {group.id === 'agent' && tab.id === 'referral' && <OutboundAgents key="referral" part="referral" />}
        {group.id === 'agent' && tab.id === 'voicemail' && <OutboundAgents key="voicemail" part="voicemail" />}
        {group.id === 'agent' && tab.id === 'leads' && <LeadCampaignSettings />}
        {group.id === 'agent' && tab.id === 'languages' && <LanguageSettings />}
        {group.id === 'automation' && <CallRules />}
        {group.id === 'system' && <Settings section={tab.id} />}
      </div>
    </div>
  );
}
