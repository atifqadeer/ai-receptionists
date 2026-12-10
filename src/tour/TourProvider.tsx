import { createContext, ReactNode, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { pageTours, Placement, Tour, TourStep, welcomeTour } from './tours';

// Product tours: a welcome tour on the first sign-in, then a short tour of
// each page the first time it is opened. What each user has seen is kept in
// this browser (localStorage), per account email.

interface TourProgress { welcomeDone: boolean; seen: string[]; auto: boolean }
const EMPTY: TourProgress = { welcomeDone: false, seen: [], auto: true };

const storageKey = (email: string) => `tour-progress:${email.toLowerCase()}`;
function loadProgress(email: string): TourProgress {
  try {
    const raw = localStorage.getItem(storageKey(email));
    return raw ? { ...EMPTY, ...JSON.parse(raw) } : EMPTY;
  } catch { return EMPTY; }
}

interface TourApi {
  /** Tour of the page that is open now (from the ? button). */
  startPageTour: () => void;
  startWelcomeTour: () => void;
  hasPageTour: boolean;
  autoTours: boolean;
  setAutoTours: (on: boolean) => void;
  resetTours: () => void;
}
const TourContext = createContext<TourApi | null>(null);
export const useTour = () => {
  const ctx = useContext(TourContext);
  if (!ctx) throw new Error('useTour must be used inside <TourProvider>');
  return ctx;
};

export function TourProvider({ email, name, page, children }: { email: string; name: string; page: string; children: ReactNode }) {
  const [progress, setProgress] = useState<TourProgress>(() => loadProgress(email));
  const [active, setActive] = useState<Tour | null>(null);

  const save = useCallback((fn: (p: TourProgress) => TourProgress) => {
    setProgress((p) => {
      const next = fn(p);
      try { localStorage.setItem(storageKey(email), JSON.stringify(next)); } catch { /* private mode: tours just show again */ }
      return next;
    });
  }, [email]);

  const addSeen = (seen: string[], id: string) => (seen.includes(id) ? seen : [...seen, id]);

  // Automatic tours: welcome first, then each page's tour on its first visit.
  useEffect(() => {
    if (active || !progress.auto) return;
    const tour = !progress.welcomeDone ? welcomeTour(name) : !progress.seen.includes(page) ? pageTours[page] : undefined;
    if (!tour) return;
    const t = window.setTimeout(() => setActive(tour), progress.welcomeDone ? 700 : 500);
    return () => window.clearTimeout(t);
  }, [page, active, progress, name]);

  const end = (finished: boolean) => {
    if (!active) return;
    // Finishing the welcome tour leads into the tour of the open page (the
    // automatic-tours effect starts it); skipping it skips that one too.
    save((p) => (active.id === 'welcome'
      ? { ...p, welcomeDone: true, seen: finished ? p.seen : addSeen(p.seen, page) }
      : { ...p, seen: addSeen(p.seen, active.id) }));
    setActive(null);
  };

  const api: TourApi = {
    startPageTour: () => pageTours[page] && setActive(pageTours[page]),
    startWelcomeTour: () => setActive(welcomeTour(name)),
    hasPageTour: !!pageTours[page],
    autoTours: progress.auto,
    setAutoTours: (on) => save((p) => ({ ...p, auto: on })),
    resetTours: () => { save(() => ({ ...EMPTY })); setActive(null); },
  };

  return (
    <TourContext.Provider value={api}>
      {children}
      {active && (
        <TourRunner
          key={active.id}
          tour={active}
          onClose={end}
          onTurnOff={() => { save((p) => ({ ...p, auto: false })); end(false); }}
        />
      )}
    </TourContext.Provider>
  );
}

/* ------------------------------------------------------------------ */

type Rect = { top: number; left: number; width: number; height: number };
const PAD = 8;           // space between the element and the highlight
const GAP = 14;          // space between the highlight and the card
const CARD_W = 340;
const WAIT_MS = 2500;    // how long to wait for an element that is still loading

const targets = (step: TourStep) => (step.target == null ? [] : Array.isArray(step.target) ? step.target : [step.target]);

function findElements(step: TourStep): HTMLElement[] {
  return targets(step).flatMap((t) => Array.from(document.querySelectorAll<HTMLElement>(`[data-tour="${t}"]`)))
    .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
}

function unionRect(els: HTMLElement[]): Rect {
  const rs = els.map((e) => e.getBoundingClientRect());
  const top = Math.min(...rs.map((r) => r.top)), left = Math.min(...rs.map((r) => r.left));
  const bottom = Math.max(...rs.map((r) => r.bottom)), right = Math.max(...rs.map((r) => r.right));
  // Clip to the screen so a tall section still gets a sensible highlight.
  const vt = Math.max(top, 4), vb = Math.min(bottom, window.innerHeight - 4);
  return { top: vt - PAD, left: left - PAD, width: right - left + PAD * 2, height: Math.max(vb - vt, 0) + PAD * 2 };
}

function placeCard(rect: Rect | null, cardH: number, pref: Placement = 'auto') {
  const vw = window.innerWidth, vh = window.innerHeight, w = Math.min(CARD_W, vw - 24);
  if (!rect) return { top: Math.max(12, (vh - cardH) / 2), left: (vw - w) / 2, width: w };
  const fits = {
    bottom: rect.top + rect.height + GAP + cardH <= vh - 12,
    top: rect.top - GAP - cardH >= 12,
    right: rect.left + rect.width + GAP + w <= vw - 12,
    left: rect.left - GAP - w >= 12,
  };
  const order: Exclude<Placement, 'auto'>[] = ['bottom', 'top', 'right', 'left'];
  const side = pref !== 'auto' && fits[pref] ? pref : order.find((s) => fits[s]);
  const clampX = (x: number) => Math.min(Math.max(x, 12), vw - w - 12);
  const clampY = (y: number) => Math.min(Math.max(y, 12), vh - cardH - 12);
  switch (side) {
    case 'bottom': return { top: rect.top + rect.height + GAP, left: clampX(rect.left + rect.width / 2 - w / 2), width: w };
    case 'top': return { top: rect.top - GAP - cardH, left: clampX(rect.left + rect.width / 2 - w / 2), width: w };
    case 'right': return { top: clampY(rect.top + rect.height / 2 - cardH / 2), left: rect.left + rect.width + GAP, width: w };
    case 'left': return { top: clampY(rect.top + rect.height / 2 - cardH / 2), left: rect.left - GAP - w, width: w };
    default: return { top: vh - cardH - 16, left: clampX(rect.left + rect.width / 2 - w / 2), width: w }; // element fills the screen
  }
}

function TourRunner({ tour, onClose, onTurnOff }: { tour: Tour; onClose: (finished: boolean) => void; onTurnOff: () => void }) {
  const [index, setIndex] = useState(0);
  const [rect, setRect] = useState<Rect | null>(null);
  const [ready, setReady] = useState(false);
  const [cardH, setCardH] = useState(180);
  const dir = useRef<1 | -1>(1);
  const els = useRef<HTMLElement[]>([]);
  const cardRef = useRef<HTMLDivElement>(null);
  const step = tour.steps[index];
  const last = index === tour.steps.length - 1;

  const go = useCallback((d: 1 | -1) => {
    dir.current = d;
    const n = index + d;
    if (n >= tour.steps.length) onClose(true);
    else setIndex(Math.max(0, n));
  }, [index, tour, onClose]);

  // Find the step's element (waiting a moment for it to load), bring it into view.
  useEffect(() => {
    setReady(false);
    els.current = [];
    if (!step.target) { setRect(null); setReady(true); return; }
    let alive = true;
    const started = Date.now();
    let timer = 0;
    const attempt = () => {
      if (!alive) return;
      const found = findElements(step);
      if (found.length) {
        els.current = found;
        const first = found[0];
        const tall = first.getBoundingClientRect().height > window.innerHeight * 0.7;
        first.scrollIntoView({ block: tall ? 'start' : 'center', inline: 'nearest', behavior: 'smooth' });
        timer = window.setTimeout(() => { if (alive) { setRect(unionRect(found)); setReady(true); } }, 380);
      } else if (Date.now() - started < WAIT_MS) {
        timer = window.setTimeout(attempt, 120);
      } else if (index + dir.current >= 0 && index + dir.current < tour.steps.length) {
        go(dir.current);                       // not on this page right now: skip it
      } else if (dir.current === 1) {
        onClose(true);
      } else {
        dir.current = 1; go(1);
      }
    };
    attempt();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [index]); // eslint-disable-line react-hooks/exhaustive-deps

  // Follow the element when the page scrolls, resizes or re-renders.
  useEffect(() => {
    if (!ready) return;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const live = els.current.filter((e) => e.isConnected);
        if (els.current.length && !live.length) { const again = findElements(step); if (again.length) els.current = again; }
        if (els.current.length) setRect(unionRect(els.current.filter((e) => e.isConnected)));
      });
    };
    window.addEventListener('resize', update);
    window.addEventListener('scroll', update, true);
    const ro = new ResizeObserver(update);
    els.current.forEach((e) => ro.observe(e));
    const poll = window.setInterval(update, 500);
    return () => { cancelAnimationFrame(frame); window.removeEventListener('resize', update); window.removeEventListener('scroll', update, true); ro.disconnect(); window.clearInterval(poll); };
  }, [ready, step]);

  useLayoutEffect(() => {
    if (cardRef.current) setCardH(cardRef.current.offsetHeight);
  }, [index, ready, rect?.width]);

  // Keyboard: arrows / Enter to move, Esc to close.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(false); }
      else if (e.key === 'ArrowRight' || e.key === 'Enter') { e.preventDefault(); go(1); }
      else if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [go, onClose]);

  useEffect(() => { if (ready) cardRef.current?.focus({ preventScroll: true }); }, [ready, index]);

  const pos = placeCard(rect, cardH, step.placement);
  const isWelcome = tour.id === 'welcome';

  return (
    <div className="fixed inset-0 z-[100]" aria-live="polite">
      {/* Blocks clicks on the page while the tour is open. */}
      <div className="absolute inset-0" onClick={(e) => e.stopPropagation()}
        style={{ background: rect ? 'transparent' : 'rgba(3,7,18,0.72)', transition: 'background 200ms' }} />

      {rect && (
        <div className="absolute rounded-xl pointer-events-none ring-2 ring-violet-400/80"
          style={{
            top: rect.top, left: rect.left, width: rect.width, height: rect.height,
            boxShadow: '0 0 0 9999px rgba(3,7,18,0.72), 0 0 24px 4px rgba(139,92,246,0.35)',
            transition: 'top 260ms ease, left 260ms ease, width 260ms ease, height 260ms ease',
          }} />
      )}

      <div ref={cardRef} role="dialog" aria-modal="true" aria-labelledby="tour-title" tabIndex={-1}
        className="absolute rounded-2xl border border-violet-500/40 bg-gray-900 shadow-2xl shadow-black/60 outline-none"
        style={{
          top: pos.top, left: pos.left, width: pos.width,
          opacity: ready ? 1 : 0, transform: ready ? 'translateY(0)' : 'translateY(6px)',
          transition: 'opacity 180ms ease, transform 180ms ease, top 260ms ease, left 260ms ease',
        }}>
        <div className="h-1 rounded-t-2xl bg-gray-800 overflow-hidden">
          <div className="h-full bg-gradient-to-r from-violet-500 to-indigo-500 transition-all duration-300"
            style={{ width: `${((index + 1) / tour.steps.length) * 100}%` }} />
        </div>
        <div className="p-5">
          <div className="flex items-start gap-3">
            {step.icon && (
              <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-violet-500 to-indigo-600 flex items-center justify-center shrink-0">
                <i className={`fa-solid ${step.icon} text-white`}></i>
              </div>
            )}
            <div className="min-w-0 flex-1">
              <p className="text-[11px] uppercase tracking-wide text-violet-300/80 mb-0.5">{tour.label} · {index + 1} of {tour.steps.length}</p>
              <h3 id="tour-title" className="text-base font-semibold text-white">{step.title}</h3>
            </div>
            <button onClick={() => onClose(false)} aria-label="Close tour" className="text-gray-500 hover:text-gray-200 -mt-1 -mr-1 p-1">
              <i className="fa-solid fa-xmark"></i>
            </button>
          </div>
          <p className="text-sm text-gray-300 mt-3 leading-relaxed">{step.body}</p>

          <div className="flex items-center gap-2 mt-5">
            {index === 0 ? (
              <button onClick={isWelcome ? onTurnOff : () => onClose(false)} className="text-xs text-gray-400 hover:text-gray-200">
                {isWelcome ? 'No thanks, skip tours' : 'Skip'}
              </button>
            ) : (
              <button onClick={() => onClose(false)} className="text-xs text-gray-400 hover:text-gray-200">Skip tour</button>
            )}
            <div className="ml-auto flex items-center gap-2">
              {index > 0 && (
                <button onClick={() => go(-1)} className="px-3 py-1.5 rounded-lg border border-gray-700 text-sm text-gray-300 hover:bg-gray-800">
                  Back
                </button>
              )}
              <button onClick={() => go(1)} autoFocus
                className="px-4 py-1.5 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 text-white text-sm font-medium hover:from-violet-700 hover:to-indigo-700">
                {last ? 'Done' : index === 0 && isWelcome ? 'Start tour' : 'Next'}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
