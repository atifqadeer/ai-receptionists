import { useState } from 'react';
import AiModelSettings from './AiModelSettings';
import { useLocalStorage } from '../hooks/useLocalStorage';
import { DEFAULT_IDENTITY, DEFAULT_BEHAVIOR, DEFAULT_KNOWLEDGE } from '../utils/agentDefaults';
import { syncAgentSettings } from '../utils/agentApi';

const LANGUAGES = ['English', 'Spanish', 'French', 'German', 'Chinese', 'Japanese', 'Portuguese'];
const input = 'w-full bg-gray-800 border border-gray-700 rounded-lg px-4 py-2.5 text-sm text-white focus:border-violet-500 outline-none';

const TOGGLES = [
  { key: 'enableNotifications', label: 'Push Notifications', desc: 'Get notified about important events' },
  { key: 'enableCallRecording', label: 'Call Recording', desc: 'Record all calls for quality assurance' },
  { key: 'enableTranscripts', label: 'Auto Transcription', desc: 'Automatically transcribe calls' },
  { key: 'autoSaveTranscripts', label: 'Auto-save Transcripts', desc: 'Save transcripts to database' },
] as const;

// System › General, one card: the company name and primary language (part
// of the agent's setup, sent to the backend agent when saved) and the
// general app preferences (kept as you change them).
function GeneralSettings() {
  const [identity, setIdentity] = useLocalStorage('agent-identity', DEFAULT_IDENTITY);
  const [behavior] = useLocalStorage('agent-behavior', DEFAULT_BEHAVIOR);
  const [knowledge] = useLocalStorage('agent-knowledge', DEFAULT_KNOWLEDGE);
  const [general, setGeneral] = useLocalStorage('settings-general', {
    enableNotifications: true,
    enableCallRecording: true,
    enableTranscripts: true,
    autoSaveTranscripts: true,
  });
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    setSaving(true);
    const ok = await syncAgentSettings({ identity, behavior, knowledge });
    setSaving(false);
    setNote(ok ? { ok: true, text: 'Saved. The agent uses the new company name and language on its next call.' }
      : { ok: false, text: 'Saved in this browser, but the backend (http://localhost:8000) is not running, so the AI agent could not be updated. Start the backend and save again.' });
    if (ok) setTimeout(() => setNote(null), 3500);
  };

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 space-y-5">
      <div>
        <h3 className="text-lg font-semibold text-white flex items-center gap-2">
          <i className="fa-solid fa-cog text-violet-400"></i>General Settings
        </h3>
        <p className="text-sm text-gray-400 mt-1">Your company, the language the agents speak, and app preferences.</p>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Company Name</label>
          <input type="text" value={identity.companyName} className={input}
            onChange={(e) => setIdentity({ ...identity, companyName: e.target.value })} />
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-300 mb-1.5">Primary Language</label>
          <select value={identity.language} className={input}
            onChange={(e) => setIdentity({ ...identity, language: e.target.value })}>
            {LANGUAGES.map((l) => <option key={l}>{l}</option>)}
          </select>
        </div>
      </div>
      <div className="space-y-3 pt-4 border-t border-gray-800">
        {TOGGLES.map((toggle) => (
          <div key={toggle.key} className="flex items-center justify-between">
            <div>
              <p className="text-sm font-medium text-gray-300">{toggle.label}</p>
              <p className="text-xs text-gray-500">{toggle.desc}</p>
            </div>
            <button
              onClick={() => setGeneral({ ...general, [toggle.key]: !general[toggle.key] })}
              className={`relative w-11 h-6 rounded-full transition-all ${general[toggle.key] ? 'bg-violet-600' : 'bg-gray-700'}`}
            >
              <div
                className="absolute top-0.5 left-0.5 w-[18px] h-[18px] rounded-full bg-white transition-transform duration-200 ease-in-out"
                style={{ transform: general[toggle.key] ? 'translateX(20px)' : 'translateX(0)' }}
              ></div>
            </button>
          </div>
        ))}
      </div>
      {note && <p className={`text-sm ${note.ok ? 'text-emerald-300' : 'text-amber-300'}`}>{note.text}</p>}
      <div className="flex justify-end pt-1">
        <button onClick={save} disabled={saving}
          className="px-5 py-2.5 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium disabled:opacity-50 flex items-center gap-2">
          <i className={`fa-solid ${saving ? 'fa-spinner fa-spin' : 'fa-save'}`}></i>Save General Settings
        </button>
      </div>
    </div>
  );
}

// `section` is set when shown inside the unified Settings page, which
// draws its own tabs; the built-in section list is then hidden.
export default function Settings({ section }: { section?: string } = {}) {
  const [ownSection, setActiveSection] = useState('general');
  const activeSection = section ?? ownSection;

  const sections = [
    { id: 'general', label: 'General', icon: 'fa-cog' },
    { id: 'ai', label: 'AI Model', icon: 'fa-brain' },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-col lg:flex-row gap-6">
        {/* Section Nav */}
        {!section && (
        <div className="lg:w-56 flex lg:flex-col gap-2 overflow-x-auto pb-2 lg:pb-0">
          {sections.map((section) => (
            <button
              key={section.id}
              onClick={() => setActiveSection(section.id)}
              className={`flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-medium transition-all whitespace-nowrap ${
                activeSection === section.id
                  ? 'bg-violet-600/20 text-violet-300 border border-violet-500/30'
                  : 'text-gray-400 hover:bg-gray-800 hover:text-gray-200'
              }`}
            >
              <i className={`fa-solid ${section.icon} w-5 text-center`}></i>
              {section.label}
            </button>
          ))}
        </div>
        )}

        {/* Content */}
        <div className="flex-1 space-y-6">
          {/* General Settings */}
          {activeSection === 'general' && <GeneralSettings />}

          {/* AI Model: saved in the backend (it has its own Save button) */}
          {activeSection === 'ai' && <AiModelSettings />}

          {/* API Keys */}
        </div>
      </div>
    </div>
  );
}
