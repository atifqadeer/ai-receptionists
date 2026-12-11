// The app's time zone: Settings › Calling › Outbound Calling › Time zone
// (backend telephony settings `timezone`, default Europe/London). Every
// date and time on screen is shown in this zone, not the zone of the PC
// the browser runs on, so screens agree with the backend's calling hours,
// Call Rules, Dashboard and Analytics.

const DEFAULT_TZ = 'Europe/London';
const KEY = 'app-timezone';

function valid(tz: string): boolean {
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

let zone: string = (() => {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved && valid(saved)) return saved;
  } catch { /* no storage */ }
  return DEFAULT_TZ;
})();

export function appTimeZone(): string {
  return zone;
}

export function setAppTimeZone(tz: string | undefined | null): void {
  const next = (tz || '').trim() || DEFAULT_TZ;
  zone = valid(next) ? next : DEFAULT_TZ;
  try { localStorage.setItem(KEY, zone); } catch { /* no storage */ }
}

// Adds the app's time zone to toLocale*String options.
export function tz(opts: Intl.DateTimeFormatOptions = {}): Intl.DateTimeFormatOptions {
  return { ...opts, timeZone: zone };
}

// YYYY-MM-DD of a moment, in the app's time zone.
export function dayKey(d: Date | string | number): string {
  const p = new Intl.DateTimeFormat('en-CA', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' })
    .formatToParts(new Date(d));
  const get = (t: string) => p.find((x) => x.type === t)?.value ?? '';
  return `${get('year')}-${get('month')}-${get('day')}`;
}

// Midnight today in the app's time zone, as epoch milliseconds.
export function startOfTodayMs(now: Date = new Date()): number {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: zone, hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(now);
  const n = (t: string) => Number(parts.find((x) => x.type === t)?.value ?? 0);
  const sinceMidnight = ((n('hour') * 60 + n('minute')) * 60 + n('second')) * 1000 + now.getMilliseconds();
  return now.getTime() - sinceMidnight;
}
