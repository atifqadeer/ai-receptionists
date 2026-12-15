import { useState, useRef, useEffect, useCallback } from 'react';
import { useLocalStorage } from '../hooks/useLocalStorage';
import { DEFAULT_IDENTITY, DEFAULT_BEHAVIOR, DEFAULT_KNOWLEDGE } from '../utils/agentDefaults';
import { syncAgentSettings, startAgentCall, askAgent, endAgentCall } from '../utils/agentApi';
import DialPad from './DialPad';
import { voiceApi } from '../utils/voiceApi';
import { tz } from '../utils/time';
import { telephonyApi } from '../utils/outboundApi';

interface CallMessage {
  id: number;
  sender: 'agent' | 'caller' | 'system';
  text: string;
  timestamp: string;
  intent?: string;
}

// Normalize speech text for echo comparison: is the microphone just
// hearing the agent's own voice coming out of the speakers?
const normalizeSpeech = (t: string) =>
  t.toLowerCase().replace(/[^a-z0-9 ]/g, ' ').replace(/\s+/g, ' ').trim();

// Key words of a question, for the offline FAQ match: filler words like
// "what" and "your" are dropped, so "what is your email" no longer
// matches the FAQ "What are your business hours?".
const FAQ_STOPWORDS = new Set(['what', 'when', 'where', 'which', 'your', 'yours', 'about', 'there', 'their', 'this', 'that', 'with', 'have', 'does', 'will', 'would', 'could', 'should', 'please', 'thanks', 'thank', 'the', 'and', 'you', 'are', 'how', 'can', 'for', 'our', 'any']);
const keyWords = (t: string) => t.toLowerCase().split(/[^a-z0-9]+/)
  .filter(w => w.length >= 3 && !FAQ_STOPWORDS.has(w))
  .map(w => (w.length > 3 && w.endsWith('s') && !w.endsWith('ss') ? w.slice(0, -1) : w));

export default function RealCallSimulator() {
  const [messages, setMessages] = useState<CallMessage[]>([]);
  const [callStatus, setCallStatus] = useState<'idle' | 'dialing' | 'active' | 'ended'>('idle');
  const [callDuration, setCallDuration] = useState(0);
  const [isListening, setIsListening] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [transcript, setTranscript] = useState('');
  const [interimTranscript, setInterimTranscript] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [phoneNumber, setPhoneNumber] = useState('');
  const [callerName, setCallerName] = useState('');
  const [callMode, setCallMode] = useState<'browser' | 'twilio'>('browser');
  const [voiceLevel, setVoiceLevel] = useState(0);
  
  const recognitionRef = useRef<any>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const animationFrameRef = useRef<number | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const durationIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  
  // Use refs to track state for callbacks (fixes stale closure issue)
  const isSpeakingRef = useRef(false);
  const callStatusRef = useRef<'idle' | 'dialing' | 'active' | 'ended'>('idle');
  const shouldListenRef = useRef(false);
  const recognitionRunningRef = useRef(false);
  const currentUtteranceRef = useRef('');
  const utteranceSeqRef = useRef(0);
  const allowInterruptsRef = useRef(true);
  // Backend call session: when set, every caller question is answered by
  // the backend agent from the knowledge base (and the AI model, when an
  // OpenAI key is configured). null = backend offline, answer locally.
  const backendCallIdRef = useRef<string | null>(null);
  // The call log: a browser test call is saved once, when it ends (or the
  // page closes during it), with the transcript shown on screen.
  const messagesRef = useRef<CallMessage[]>([]);
  const callLogRef = useRef<{ startedAt: string; number: string; name: string; agent: string; saved: boolean } | null>(null);
  useEffect(() => { messagesRef.current = messages; }, [messages]);
  const saveBrowserCall = (farewell?: string) => {
    const c = callLogRef.current;
    if (!c || c.saved) return;
    c.saved = true;
    const turns = messagesRef.current
      .filter((m) => m.sender !== 'system')
      .map((m) => ({ role: m.sender as 'agent' | 'caller', text: m.text }));
    if (farewell) turns.push({ role: 'agent', text: farewell });
    telephonyApi.logBrowserCall({
      number: c.number, name: c.name, agent_name: c.agent,
      started_at: c.startedAt, ended_at: new Date().toISOString(), transcript: turns,
    }).catch(() => { /* backend not running: nothing to log to */ });
  };
  // Closing or reloading the page mid-call still logs it.
  useEffect(() => {
    const onHide = () => { if (callStatusRef.current === 'active' || callStatusRef.current === 'dialing') saveBrowserCall(); };
    window.addEventListener('pagehide', onHide);
    return () => { window.removeEventListener('pagehide', onHide); onHide(); };
  }, []);
  // The live voice (Deepgram / Cartesia, through the backend). Without one
  // the browser's own voices are used.
  const liveAudioRef = useRef<HTMLAudioElement | null>(null);
  const finishSpeechRef = useRef<(() => void) | null>(null);
  const liveTtsRef = useRef(false);
  // Pace (Settings > Live Voice > Pace): speaking speed for the browser
  // voice (the live voice gets it from the backend) and the pause before replying.
  const speakingRateRef = useRef<number | null>(null);
  const replyPauseRef = useRef(1.0);
  const [voiceLabel, setVoiceLabel] = useState('Browser voice');

  useEffect(() => {
    voiceApi.getSettings().then((s) => {
      liveTtsRef.current = s.tts_active !== 'windows';
      if (typeof s.speaking_rate === 'number') speakingRateRef.current = s.speaking_rate;
      if (typeof s.reply_pause === 'number') replyPauseRef.current = s.reply_pause;
      if (s.tts_active === 'deepgram') {
        const id = s.deepgram.tts_voice.replace(/^aura-2-|-en$/g, '');
        setVoiceLabel(`${id.charAt(0).toUpperCase()}${id.slice(1)} (Deepgram)`);
      } else if (s.tts_active === 'elevenlabs') {
        setVoiceLabel(`${s.elevenlabs.voice_name || 'ElevenLabs voice'} (ElevenLabs)`);
      } else if (s.tts_active === 'cartesia') {
        setVoiceLabel(`${s.cartesia.voice_name || 'Cartesia voice'} (Cartesia)`);
      } else {
        setVoiceLabel('Browser voice (no live voice set up)');
      }
    }).catch(() => { liveTtsRef.current = false; });
  }, []);

  // Stop whatever the agent is saying (live audio or browser speech).
  const stopSpeaking = () => {
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) window.speechSynthesis.cancel();
    const audio = liveAudioRef.current;
    liveAudioRef.current = null;
    if (audio) {
      audio.onended = null;
      audio.onerror = null;
      audio.pause();
      audio.removeAttribute('src');
    }
    const finish = finishSpeechRef.current;
    finishSpeechRef.current = null;
    finish?.();
  };

  // Keep recognition running for the whole call. It is restarted from
  // recognition.onend whenever the browser stops it (silence timeouts,
  // transient errors), independent of whether the agent is speaking —
  // the microphone must never depend on the speech lifecycle.
  const ensureListening = () => {
    const recognition = recognitionRef.current;
    if (!recognition || recognitionRunningRef.current) return;
    if (!shouldListenRef.current || callStatusRef.current !== 'active') return;
    try {
      recognition.start();
    } catch (e) { /* already starting */ }
  };

  const [identity] = useLocalStorage('agent-identity', DEFAULT_IDENTITY);

  const [behavior] = useLocalStorage('agent-behavior', DEFAULT_BEHAVIOR);

  const [knowledge] = useLocalStorage('agent-knowledge', DEFAULT_KNOWLEDGE);

  // Keep refs in sync with state
  useEffect(() => {
    isSpeakingRef.current = isSpeaking;
  }, [isSpeaking]);

  useEffect(() => {
    callStatusRef.current = callStatus;
  }, [callStatus]);

  useEffect(() => {
    allowInterruptsRef.current = behavior.allowInterrupts !== false;
  }, [behavior.allowInterrupts]);

  const speechRecognitionSupported = typeof window !== 'undefined' && 
    ('SpeechRecognition' in window || 'webkitSpeechRecognition' in window);
  const speechSynthesisSupported = typeof window !== 'undefined' && 'speechSynthesis' in window;

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  useEffect(() => {
    if (callStatus === 'active') {
      durationIntervalRef.current = setInterval(() => {
        setCallDuration(prev => prev + 1);
      }, 1000);
    } else {
      if (durationIntervalRef.current) {
        clearInterval(durationIntervalRef.current);
      }
    }
    return () => {
      if (durationIntervalRef.current) {
        clearInterval(durationIntervalRef.current);
      }
    };
  }, [callStatus]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      if (recognitionRef.current) {
        try {
          recognitionRef.current.abort();
        } catch (e) {}
      }
      stopSpeaking();
      if (audioContextRef.current) {
        audioContextRef.current.close();
      }
      if (animationFrameRef.current) {
        cancelAnimationFrame(animationFrameRef.current);
      }
    };
  }, []);

  const formatDuration = (seconds: number) => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  };

  // Detect intent
  const detectIntent = useCallback((text: string): string => {
    const lower = text.toLowerCase();
    
    if (knowledge.faqs && knowledge.faqs.length > 0) {
      // Best-matching FAQ, and it must cover most of the FAQ's key words.
      const msgWords = new Set(keyWords(text));
      let bestQ: string | null = null;
      let bestScore = 0;
      for (const faq of knowledge.faqs) {
        if (!faq.q?.trim() || !faq.a?.trim()) continue;
        const qWords = Array.from(new Set(keyWords(faq.q)));
        if (qWords.length === 0) continue;
        const shared = qWords.filter(w => msgWords.has(w)).length;
        if (shared < Math.min(2, qWords.length) || shared * 3 < qWords.length * 2) continue;
        const score = shared / new Set([...qWords, ...msgWords]).size;
        if (score > bestScore) { bestQ = faq.q; bestScore = score; }
      }
      if (bestQ) return `FAQ:${bestQ}`;
    }
    
    if (lower.includes('appointment') || lower.includes('book') || lower.includes('schedule') || lower.includes('meeting')) return 'Appointment Booking';
    if (lower.includes('hours') || lower.includes('open') || lower.includes('close') || lower.includes('when')) return 'Business Hours';
    if (lower.includes('support') || lower.includes('technical') || lower.includes('bug') || lower.includes('error') || lower.includes('problem')) return 'Technical Support';
    if (lower.includes('manager') || lower.includes('speak') || lower.includes('human') || lower.includes('person') || lower.includes('transfer')) return 'Transfer Request';
    if (lower.includes('service') || lower.includes('offer') || lower.includes('provide')) return 'General Inquiry';
    if (lower.includes('complaint') || lower.includes('unhappy') || lower.includes('angry')) return 'Complaint';
    if (lower.includes('price') || lower.includes('cost') || lower.includes('how much')) return 'Pricing';
    if (lower.includes('address') || lower.includes('location') || lower.includes('where')) return 'Location';
    if (lower.includes('email') || lower.includes('contact') || lower.includes('phone')) return 'Contact Info';
    if (lower.includes('hello') || lower.includes('hi') || lower.includes('hey')) return 'Greeting';
    if (lower.includes('thank') || lower.includes('bye') || lower.includes('goodbye')) return 'Closing';
    
    return 'General Inquiry';
  }, [knowledge.faqs]);

  // The free-form knowledge from Agent Setup (Company Knowledge text +
  // uploaded .md documents), split into searchable passages: one fact
  // per line; long lines split into sentences; Markdown cleaned;
  // table rows become "Header: value." passages.
  const kbPassages = (info: string): string[] => {
    const clean = (s: string) => s
      .replace(/^#+\s*/, '')
      .replace(/^\s*>\s?/, '')
      .replace(/^[\s\-•*]+|[\s\-•*]+$/g, '')
      .replace(/\*\*/g, '')
      .replace(/__/g, '')
      .trim();
    const cells = (s: string) => s.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim()).filter(Boolean);
    const lines = (info || '').split('\n');
    const out: string[] = [];
    let i = 0;
    while (i < lines.length) {
      const raw = lines[i];
      if (raw.includes('|') && i + 1 < lines.length && lines[i + 1].includes('-') && /^[|:\-\s]+$/.test(lines[i + 1].trim())) {
        const header = cells(raw).map(clean);
        i += 2;
        while (i < lines.length && lines[i].includes('|')) {
          const row = cells(lines[i]).map(clean);
          if (header.length && row.length === header.length) {
            out.push(header.map((h, j) => `${h}: ${row[j]}`).join('. ') + '.');
          } else if (row.length) {
            out.push(row.join(' — '));
          }
          i++;
        }
        continue;
      }
      const line0 = raw.trim();
      i++;
      if (!line0 || /^[|:\-\s]+$/.test(line0)) continue;
      let line = clean(line0);
      if (line.includes('|')) line = line.replace(/\s*\|\s*/g, ' — ').replace(/^[—\s]+|[—\s]+$/g, '').trim();
      if (!line) continue;
      if (line.length > 220) {
        line.split(/(?<=[.!?])\s+/).forEach(p => { if (p.trim().length > 15) out.push(p.trim()); });
      } else {
        out.push(line);
      }
    }
    return out;
  };

  // Free-form knowledge from Agent Setup: the agent answers company
  // questions from that knowledge, passage by passage.
  const findCompanyInfoAnswer = (text: string): string | null => {
    const stop = new Set(['what', 'when', 'where', 'which', 'your', 'yours', 'about', 'there', 'their', 'this', 'that', 'with', 'have', 'does', 'will', 'would', 'could', 'should', 'please', 'thanks', 'thank']);
    const sig = (t: string) => t.toLowerCase().split(/[^a-z0-9]+/)
      .filter(w => w.length > 3 && !stop.has(w))
      .map(w => (w.length > 4 && w.endsWith('s') ? w.slice(0, -1) : w));
    const combined = [knowledge.companyInfo ?? '', ...(knowledge.documents ?? []).map(d => d.content)].join('\n');
    const passages = kbPassages(combined);
    if (passages.length === 0) return null;
    const lower = text.toLowerCase();
    if ((lower.includes('about') && (lower.includes('company') || lower.includes('business')))
      || lower.includes('who are you') || lower.includes('your company') || lower.includes('your business')) {
      let overview = passages[0];
      if (passages.length > 1 && overview.length < 160) overview += ' ' + passages[1];
      return overview;
    }
    const msgWords = new Set(sig(text));
    if (msgWords.size === 0) return null;
    let best: string | null = null;
    let bestShared = 0;
    for (const p of passages) {
      const shared = sig(p).filter(w => msgWords.has(w)).length;
      if (shared > bestShared) { best = p; bestShared = shared; }
    }
    const needed = msgWords.size === 1 ? 1 : 2;
    if (best && bestShared >= needed && bestShared * 2 >= msgWords.size) return best;
    return null;
  };

  // Generate response
  const generateResponse = useCallback((text: string, intent: string): string => {
    if (intent.startsWith('FAQ:')) {
      const question = intent.substring(4);
      const faq = knowledge.faqs?.find(f => f.q === question);
      if (faq) return faq.a;
    }

    const companyAnswer = findCompanyInfoAnswer(text);
    if (companyAnswer) return companyAnswer;

    const responses: Record<string, string[]> = {
      'Appointment Booking': [
        `I'd be happy to help you book an appointment! We're available ${knowledge.businessHours}. What date and time works best for you?`,
        `Great! I can schedule that for you. Our hours are ${knowledge.businessHours}. When would you like to come in?`,
      ],
      'Business Hours': [
        `Our business hours are ${knowledge.businessHours}. Is there anything else I can help you with?`,
        `We're open ${knowledge.businessHours}. Would you like to schedule a visit?`,
      ],
      'Technical Support': [
        `I understand you're having technical difficulties. Could you describe the problem in more detail?`,
        `I'm sorry to hear you're having issues. Let me help you troubleshoot. What's happening?`,
      ],
      'Transfer Request': [
        `I'd be happy to connect you with a specialist. Would you like me to transfer you now?`,
        `Of course! Let me get you connected with the right person.`,
      ],
      'General Inquiry': [
        `We offer ${knowledge.services}. You can reach us at ${knowledge.email} or ${knowledge.phone}. What else can I help with?`,
        `Our services include ${knowledge.services}. For more info, email us at ${knowledge.email}.`,
      ],
      'Complaint': [
        `I'm sorry to hear that. Could you tell me more about what happened so I can help?`,
        `I apologize for the inconvenience. Let me make sure this gets addressed properly.`,
      ],
      'Pricing': [
        `Our pricing varies based on your needs. We offer ${knowledge.services}. Want me to connect you with sales?`,
      ],
      'Location': [
        knowledge.address
          ? `We're located at ${knowledge.address}. Is there anything else I can help you with?`
          : `For our exact address, please contact us at ${knowledge.phone} or ${knowledge.email}.`,
      ],
      'Contact Info': [
        `You can reach us at ${knowledge.phone} or ${knowledge.email}. We're available ${knowledge.businessHours}.`,
      ],
      'Greeting': [
        `Hello! How can I assist you today?`,
        `Hi there! What can I help you with?`,
      ],
      'Closing': [
        `Thank you for calling! Have a wonderful day.`,
        `You're welcome! Goodbye!`,
      ],
    };
    
    const intentResponses = responses[intent] || responses['General Inquiry'];
    return intentResponses[Math.floor(Math.random() * intentResponses.length)];
  }, [knowledge]);

  // Handle caller speech
  const handleCallerSpeech = useCallback(async (text: string) => {
    const heardAt = Date.now();
    const now = new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' }));
    
    setMessages(prev => [...prev, {
      id: Date.now(),
      sender: 'caller',
      text: text,
      timestamp: now,
    }]);
    
    setTranscript('');

    // The backend agent answers from the knowledge base. Only when it
    // cannot be reached does the call fall back to in-browser matching.
    let response: string;
    let intent: string;
    const backendAnswer = backendCallIdRef.current
      ? await askAgent(backendCallIdRef.current, text)
      : null;
    if (backendAnswer) {
      response = backendAnswer.message;
      intent = backendAnswer.intent;
    } else {
      intent = detectIntent(text);
      response = generateResponse(text, intent);
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    if (callStatusRef.current !== 'active') return;

    setMessages(prev => [...prev, {
      id: Date.now() + 1,
      sender: 'agent',
      text: response,
      timestamp: new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' })),
      intent: intent,
    }]);

    // A natural pause before replying (the saved reply pause).
    const wait = replyPauseRef.current * 1000 - (Date.now() - heardAt);
    if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
    if (callStatusRef.current !== 'active') return;

    await speakText(response);
  }, [detectIntent, generateResponse]);

  // The browser's own voice: only used when no live voice is set up, or
  // the backend can't be reached.
  const findBrowserVoice = (): SpeechSynthesisVoice | null => {
    const voices = window.speechSynthesis.getVoices();
    return voices.find(v => v.lang.startsWith('en')) || voices[0] || null;
  };

  // Speak text: the live voice streamed from the backend (it starts
  // playing on the first audio), else the browser's voice.
  const speakText = (text: string): Promise<void> => {
    return new Promise((resolve) => {
      stopSpeaking();

      // Track which utterance is current so a late end event from an
      // interrupted utterance cannot clear the state of its successor.
      const seq = ++utteranceSeqRef.current;
      currentUtteranceRef.current = normalizeSpeech(text);
      let done = false;

      const onStart = () => {
        setIsSpeaking(true);
        // The microphone stays ON while the agent speaks when barge-in
        // is allowed — that is what makes interruption possible. It is
        // only paused while speaking when barge-in is switched off.
        if (!allowInterruptsRef.current && recognitionRef.current) {
          try {
            recognitionRef.current.stop();
          } catch (e) {}
        }
      };

      const finish = () => {
        if (done) return;
        done = true;
        if (finishSpeechRef.current === finish) finishSpeechRef.current = null;
        if (seq === utteranceSeqRef.current) {
          setIsSpeaking(false);
          currentUtteranceRef.current = '';
          // With barge-in off the mic was paused; resume it now.
          if (!allowInterruptsRef.current) ensureListening();
        }
        resolve();
      };
      finishSpeechRef.current = finish;

      const speakWithBrowser = () => {
        if (!speechSynthesisSupported) { finish(); return; }
        const utterance = new SpeechSynthesisUtterance(text);
        const voice = findBrowserVoice();
        if (voice) utterance.voice = voice;
        utterance.rate = (identity.speakingRate && identity.speakingRate !== 1 ? identity.speakingRate : speakingRateRef.current) || 1;
        utterance.pitch = identity.pitch || 1;
        utterance.onstart = onStart;
        utterance.onend = finish;
        utterance.onerror = finish;
        window.speechSynthesis.speak(utterance);
      };

      if (!liveTtsRef.current) { speakWithBrowser(); return; }

      const audio = new Audio(voiceApi.speakUrl(text));
      liveAudioRef.current = audio;
      let started = false;
      let failed = false;
      const fail = () => {
        if (failed || liveAudioRef.current !== audio) return;
        failed = true;
        liveAudioRef.current = null;
        // Nothing played yet: say it with the browser voice instead.
        if (!started && seq === utteranceSeqRef.current && !done) speakWithBrowser();
        else finish();
      };
      audio.onplaying = () => { if (!started) { started = true; onStart(); } };
      audio.onended = () => { if (liveAudioRef.current === audio) liveAudioRef.current = null; finish(); };
      audio.onerror = fail;
      audio.play().catch(fail);
    });
  };

  // Initialize speech recognition
  const initRecognition = () => {
    if (!speechRecognitionSupported) {
      setError('Speech recognition not supported. Please use Chrome or Edge.');
      return null;
    }

    const SpeechRecognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    const recognition = new SpeechRecognition();
    
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = 'en-US';

    recognition.onstart = () => {
      recognitionRunningRef.current = true;
      setIsListening(true);
      setError(null);
    };

    recognition.onresult = (event: any) => {
      let interim = '';
      let final = '';

      for (let i = event.resultIndex; i < event.results.length; i++) {
        const t = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          final += t;
        } else {
          interim += t;
        }
      }

      const heard = final || interim;

      // While the agent is speaking, the microphone is still live
      // (barge-in). Decide whether what was heard is the caller
      // interrupting, or just the agent's own voice echoing back
      // from the speakers.
      if (isSpeakingRef.current && heard.trim()) {
        const heardNorm = normalizeSpeech(heard);
        const uttNorm = currentUtteranceRef.current;
        const isEcho = heardNorm.length >= 3 && uttNorm !== '' && uttNorm.includes(heardNorm);
        if (isEcho) {
          // The agent hearing itself: never show it, never answer it.
          if (!final) setInterimTranscript('');
          return;
        }
        if (!allowInterruptsRef.current) {
          // Barge-in is off: the agent finishes its turn undisturbed.
          return;
        }
        // BARGE-IN: the caller is speaking over the agent — stop the
        // agent immediately, and take the caller's finished sentence
        // as the next turn.
        stopSpeaking();
        setIsSpeaking(false);
        if (final) {
          setTranscript(final);
          setInterimTranscript('');
          handleCallerSpeech(final);
        } else {
          setInterimTranscript(interim);
        }
        return;
      }

      setInterimTranscript(interim);

      if (final) {
        setTranscript(final);
        handleCallerSpeech(final);
      }
    };

    recognition.onerror = (event: any) => {
      console.error('Speech recognition error:', event.error);
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        setError('Microphone access denied. Please allow microphone access.');
        shouldListenRef.current = false;
        setIsListening(false);
      }
      // 'no-speech', 'aborted', 'network' and friends are transient:
      // recognition.onend fires next and restarts listening.
    };

    recognition.onend = () => {
      recognitionRunningRef.current = false;
      setInterimTranscript('');
      // Keep listening for the whole call — whether or not the agent
      // is speaking right now. Previously the restart was skipped
      // while the agent spoke, which could leave the call deaf.
      if (callStatusRef.current === 'active' && shouldListenRef.current) {
        setTimeout(() => ensureListening(), 150);
      } else {
        setIsListening(false);
      }
    };

    return recognition;
  };

  // Initialize microphone
  const initMicrophone = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      audioContextRef.current = new AudioContext();
      const source = audioContextRef.current.createMediaStreamSource(stream);
      analyserRef.current = audioContextRef.current.createAnalyser();
      analyserRef.current.fftSize = 256;
      source.connect(analyserRef.current);
      
      const updateVoiceLevel = () => {
        if (analyserRef.current) {
          const data = new Uint8Array(analyserRef.current.frequencyBinCount);
          analyserRef.current.getByteFrequencyData(data);
          const avg = data.reduce((a, b) => a + b, 0) / data.length;
          setVoiceLevel(Math.min(100, (avg / 128) * 100));
        }
        animationFrameRef.current = requestAnimationFrame(updateVoiceLevel);
      };
      updateVoiceLevel();
    } catch (err) {
      console.error('Microphone error:', err);
      setError('Could not access microphone. Please check permissions.');
    }
  };

  const stopMicrophone = () => {
    if (animationFrameRef.current) {
      cancelAnimationFrame(animationFrameRef.current);
    }
    if (audioContextRef.current) {
      audioContextRef.current.close();
    }
    setVoiceLevel(0);
  };

  // Start call
  const startCall = async (number = phoneNumber, name = callerName) => {
    setPhoneNumber(number);
    setCallerName(name);
    setError(null);
    setCallStatus('dialing');
    setCallDuration(0);
    setMessages([]);
    shouldListenRef.current = false;
    callLogRef.current = { startedAt: new Date().toISOString(), number, name, agent: identity.agentName, saved: false };
    
    await initMicrophone();

    // Send the current Agent Setup knowledge to the backend and open a
    // backend call session; the agent answers from that knowledge.
    backendCallIdRef.current = null;
    const synced = await syncAgentSettings({ identity, behavior, knowledge });
    if (synced) {
      backendCallIdRef.current = await startAgentCall(name, number);
    }

    // Fresh recognition for every call, so its handlers always use
    // the latest knowledge base and settings.
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch (e) {}
      recognitionRef.current = null;
    }
    recognitionRef.current = initRecognition();

    await new Promise(resolve => setTimeout(resolve, 2000));

    setCallStatus('active');
    callStatusRef.current = 'active';

    const now = new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' }));
    setMessages([{
      id: 1,
      sender: 'system',
      text: `Call connected with ${identity.agentName} at ${identity.companyName}`,
      timestamp: now,
    }, {
      id: 3,
      sender: 'system',
      text: backendCallIdRef.current
        ? 'AI agent connected: answers come from your knowledge base.'
        : 'Backend not reachable (http://localhost:8010): using basic offline answers. Start the backend for reliable knowledge-base answers.',
      timestamp: now,
    }]);

    // Start listening BEFORE the greeting is spoken: the caller can
    // interrupt even the greeting, and from here on the microphone
    // lifecycle no longer depends on the agent's speech at all.
    shouldListenRef.current = true;
    ensureListening();

    setMessages(prev => [...prev, {
      id: 2,
      sender: 'agent',
      text: behavior.greeting,
      timestamp: new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' })),
    }]);

    await speakText(behavior.greeting);
  };

  // End call
  const endCall = async () => {
    saveBrowserCall(callStatus === 'active' ? behavior.farewell : undefined);
    shouldListenRef.current = false;
    currentUtteranceRef.current = '';
    if (backendCallIdRef.current) {
      endAgentCall(backendCallIdRef.current);
      backendCallIdRef.current = null;
    }

    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch (e) {}
    }

    stopSpeaking();
    stopMicrophone();
    
    if (callStatus === 'active') {
      await speakText(behavior.farewell);
      
      setMessages(prev => [...prev, {
        id: Date.now(),
        sender: 'agent',
        text: behavior.farewell,
        timestamp: new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' })),
      }]);
    }
    
    setCallStatus('ended');
    setIsListening(false);
    
    setMessages(prev => [...prev, {
      id: Date.now() + 1,
      sender: 'system',
      text: `Call ended - Duration: ${formatDuration(callDuration)}`,
      timestamp: new Date().toLocaleTimeString('en-US', tz({ hour: '2-digit', minute: '2-digit', second: '2-digit' })),
    }]);
  };

  // New call
  const newCall = () => {
    setCallStatus('idle');
    setCallDuration(0);
    setMessages([]);
    setTranscript('');
    setInterimTranscript('');
    setError(null);
    setIsListening(false);
    setIsSpeaking(false);
    shouldListenRef.current = false;
    currentUtteranceRef.current = '';
  };

  // Idle state: the dial pad (real calls over SIP, or a browser test call)
  if (callStatus === 'idle') {
    return (
      <div className="space-y-4">
        {(!speechRecognitionSupported || !speechSynthesisSupported) && (
          <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30">
            <p className="text-sm text-amber-300 flex items-start gap-2">
              <i className="fa-solid fa-triangle-exclamation mt-0.5"></i>
              <span>The browser test call needs speech features: please use Chrome or Edge. Real calls from the dial pad still work.</span>
            </p>
          </div>
        )}
        <DialPad
          agentName={identity.agentName}
          companyName={identity.companyName}
          voice={voiceLabel}
          browserReady={speechRecognitionSupported && speechSynthesisSupported}
          onBrowserCall={(number, name) => startCall(number, name)}
        />
      </div>
    );
  }

  // Dialing state
  if (callStatus === 'dialing') {
    return (
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-8 text-center">
        <div className="w-20 h-20 rounded-full bg-gradient-to-br from-emerald-500 to-teal-600 flex items-center justify-center mx-auto mb-4 animate-pulse">
          <i className="fa-solid fa-phone text-white text-3xl"></i>
        </div>
        <h3 className="text-xl font-bold text-white mb-2">Connecting...</h3>
        <p className="text-sm text-gray-400">Preparing microphone and AI agent...</p>
      </div>
    );
  }

  // Active/Ended call
  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 h-[calc(100vh-180px)]">
      <div className="lg:col-span-2 bg-gray-900 rounded-xl border border-gray-800 flex flex-col overflow-hidden">
        {/* Header */}
        <div className="p-4 border-b border-gray-800 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className={`w-3 h-3 rounded-full ${
              callStatus === 'active' ? 'bg-emerald-400 animate-pulse' : 'bg-red-400'
            }`}></div>
            <div>
              <p className="text-sm font-medium text-white">
                {callStatus === 'active' ? 'Call in Progress' : 'Call Ended'}
              </p>
              <p className="text-xs text-gray-400">
                Duration: {formatDuration(callDuration)} • {identity.agentName}
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            {callStatus === 'active' && (
              <button
                onClick={endCall}
                className="px-4 py-2 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400 text-sm hover:bg-red-500/20 transition-all flex items-center gap-2"
              >
                <i className="fa-solid fa-phone-slash"></i>
                End Call
              </button>
            )}
            {callStatus === 'ended' && (
              <button
                onClick={newCall}
                className="px-4 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-sm hover:bg-emerald-500/20 transition-all flex items-center gap-2"
              >
                <i className="fa-solid fa-phone"></i>
                New Call
              </button>
            )}
          </div>
        </div>

        {/* Voice Status */}
        {callStatus === 'active' && (
          <div className="p-4 border-b border-gray-800 bg-gradient-to-r from-violet-600/5 to-indigo-600/5">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-2">
                <div className={`w-2 h-2 rounded-full ${
                  isSpeaking ? 'bg-violet-400 animate-pulse' : 
                  isListening ? 'bg-emerald-400 animate-pulse' : 
                  'bg-gray-500'
                }`}></div>
                <span className="text-xs text-gray-400">
                  {isSpeaking ? `${identity.agentName} speaking...` : 
                   isListening ? 'Listening...' : 
                   'Automatic voice detection active'}
                </span>
              </div>
              <div className="flex items-center gap-2 text-xs text-gray-500">
                <i className="fa-solid fa-microphone"></i>
                <span>Auto-listening</span>
              </div>
            </div>
            
            <div className="h-2 bg-gray-800 rounded-full overflow-hidden">
              <div 
                className={`h-full transition-all duration-100 ${
                  isSpeaking ? 'bg-gradient-to-r from-violet-500 to-purple-500' :
                  isListening ? 'bg-gradient-to-r from-emerald-500 to-teal-500' :
                  'bg-gradient-to-r from-gray-600 to-gray-700'
                }`}
                style={{ width: `${voiceLevel}%` }}
              ></div>
            </div>
            
            {(interimTranscript || transcript) && (
              <div className="mt-2 p-2 rounded bg-gray-800/50">
                <p className="text-xs text-gray-400 mb-1">
                  <i className="fa-solid fa-microphone mr-1"></i>
                  Live Transcript:
                </p>
                <p className="text-sm text-white">
                  {transcript}
                  <span className="text-gray-500 italic">{interimTranscript}</span>
                </p>
              </div>
            )}
          </div>
        )}

        {/* Messages */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3 min-h-[300px] max-h-[500px]">
          {messages.map((msg) => (
            <div key={msg.id} className={`flex ${msg.sender === 'system' ? 'justify-center' : msg.sender === 'caller' ? 'justify-end' : 'justify-start'}`}>
              {msg.sender === 'system' ? (
                <div className="px-4 py-1.5 rounded-full bg-gray-800 text-xs text-gray-400">
                  <i className="fa-solid fa-circle-info mr-1"></i>
                  {msg.text}
                </div>
              ) : (
                <div className={`max-w-[80%] ${msg.sender === 'caller' ? 'order-1' : ''}`}>
                  <div className={`px-4 py-3 rounded-2xl ${
                    msg.sender === 'agent'
                      ? 'bg-gray-800 border border-gray-700 rounded-bl-md'
                      : 'bg-violet-600 rounded-br-md'
                  }`}>
                    <p className="text-sm text-white">{msg.text}</p>
                  </div>
                  <div className={`flex items-center gap-2 mt-1 ${msg.sender === 'caller' ? 'justify-end' : ''}`}>
                    <span className="text-xs text-gray-500">{msg.timestamp}</span>
                    {msg.intent && (
                      <span className="text-xs px-1.5 py-0.5 rounded bg-violet-500/10 text-violet-400">
                        {msg.intent}
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>
          ))}
          {isSpeaking && (
            <div className="flex justify-start">
              <div className="px-4 py-3 rounded-2xl bg-gray-800 border border-gray-700 rounded-bl-md">
                <div className="flex gap-1">
                  <div className="w-2 h-2 rounded-full bg-violet-400 animate-bounce" style={{ animationDelay: '0ms' }}></div>
                  <div className="w-2 h-2 rounded-full bg-violet-400 animate-bounce" style={{ animationDelay: '150ms' }}></div>
                  <div className="w-2 h-2 rounded-full bg-violet-400 animate-bounce" style={{ animationDelay: '300ms' }}></div>
                </div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Status Bar */}
        {callStatus === 'active' && (
          <div className="p-4 border-t border-gray-800">
            <div className={`w-full py-4 rounded-xl font-semibold transition-all flex items-center justify-center gap-3 ${
              isSpeaking
                ? 'bg-violet-600/20 border border-violet-500/30 text-violet-300'
                : isListening
                ? 'bg-emerald-600/20 border border-emerald-500/30 text-emerald-300'
                : 'bg-gray-800/50 border border-gray-700/50 text-gray-400'
            }`}>
              {isSpeaking ? (
                <>
                  <div className="flex gap-1">
                    <div className="w-1 h-4 bg-violet-400 rounded animate-pulse" style={{ animationDelay: '0ms' }}></div>
                    <div className="w-1 h-4 bg-violet-400 rounded animate-pulse" style={{ animationDelay: '150ms' }}></div>
                    <div className="w-1 h-4 bg-violet-400 rounded animate-pulse" style={{ animationDelay: '300ms' }}></div>
                  </div>
                  <span className="text-lg">{identity.agentName} is speaking...</span>
                </>
              ) : isListening ? (
                <>
                  <i className="fa-solid fa-microphone text-xl animate-pulse"></i>
                  <span className="text-lg">🎤 Listening... Just speak naturally</span>
                </>
              ) : (
                <>
                  <i className="fa-solid fa-circle text-xl"></i>
                  <span className="text-lg">Ready - Start speaking anytime</span>
                </>
              )}
            </div>
            <p className="text-xs text-gray-500 text-center mt-2">
              {isSpeaking 
                ? '💡 You can interrupt by speaking - the agent will stop automatically'
                : isListening
                ? '💡 The AI will respond when you finish speaking'
                : '💡 Automatic voice detection is active - no buttons needed'}
            </p>
          </div>
        )}
      </div>

      {/* Side Panel */}
      <div className="space-y-4">
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-5">
          <h3 className="text-sm font-semibold text-white mb-3 flex items-center gap-2">
            <i className="fa-solid fa-circle-info text-violet-400"></i>
            Call Information
          </h3>
          <div className="space-y-2 text-sm">
            <div className="flex justify-between">
              <span className="text-gray-400">Agent</span>
              <span className="text-white">{identity.agentName}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-gray-400">Voice</span>
              <span className="text-white">{voiceLabel}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-gray-400">Duration</span>
              <span className="text-white">{formatDuration(callDuration)}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-gray-400">Messages</span>
              <span className="text-white">{messages.filter(m => m.sender !== 'system').length}</span>
            </div>
          </div>
        </div>

        <div className="bg-gray-900 rounded-xl border border-gray-800 p-5">
          <h3 className="text-sm font-semibold text-white mb-3 flex items-center gap-2">
            <i className="fa-solid fa-brain text-violet-400"></i>
            Detected Intents
          </h3>
          <div className="space-y-2">
            {messages.filter(m => m.intent).length === 0 ? (
              <p className="text-xs text-gray-500 text-center py-3">No intents detected yet</p>
            ) : (
              messages.filter(m => m.intent).map((m, idx) => (
                <div key={idx} className="flex items-center justify-between p-2 rounded-lg bg-gray-800/50">
                  <span className="text-xs text-gray-300">{m.intent}</span>
                  <span className="text-xs text-gray-500">{m.timestamp}</span>
                </div>
              ))
            )}
          </div>
        </div>

        {error && (
          <div className="bg-red-500/10 border border-red-500/30 rounded-xl p-4">
            <p className="text-sm text-red-300 flex items-start gap-2">
              <i className="fa-solid fa-triangle-exclamation mt-0.5"></i>
              <span>{error}</span>
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
