// Работаем с «локальным» временем пользователя в виде строк "YYYY-MM-DD HH:MM".
// Для арифметики превращаем строку в Date как будто это UTC — так нет возни с часовыми поясами.

export const WD = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
export const WD_SHORT = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс'];

export function nowLocal(tz: string, at: Date = new Date()): string {
  const p: Record<string, string> = {};
  for (const x of new Intl.DateTimeFormat('en-GB', {
    timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(at)) p[x.type] = x.value;
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

export const toDate = (s: string) => new Date((s.length === 10 ? s + ' 00:00' : s).replace(' ', 'T') + ':00Z');
export const fromDate = (d: Date) => d.toISOString().slice(0, 16).replace('T', ' ');
export const addMin = (s: string, m: number) => fromDate(new Date(toDate(s).getTime() + m * 60000));
export const addDays = (s: string, d: number) => addMin(s, d * 1440);
export const weekday = (s: string) => (toDate(s).getUTCDay() + 6) % 7; // 0 = понедельник
export const dayOf = (s: string) => s.slice(0, 10);
export const ddmm = (s: string) => `${s.slice(8, 10)}.${s.slice(5, 7)}`;
export const hhmm = (s: string) => s.slice(11, 16);
export const daysBetween = (a: string, b: string) =>
  Math.round((toDate(dayOf(b)).getTime() - toDate(dayOf(a)).getTime()) / 86400000);

/** «сегодня 18:00», «завтра», «пт 04.12 18:00», «25.12.2026» */
export function fmtDue(due: string | null, hasTime: number | boolean, now: string): string {
  if (!due) return 'без срока';
  const delta = daysBetween(now, due);
  let day = ({ 0: 'сегодня', 1: 'завтра', [-1]: 'вчера' } as Record<number, string>)[delta];
  if (!day) day = delta > 1 && delta < 7 ? `${WD_SHORT[weekday(due)]} ${ddmm(due)}` : `${ddmm(due)}.${due.slice(0, 4)}`;
  return hasTime ? `${day} ${hhmm(due)}` : day;
}

/** Короткая метка для кнопки: «18:00», «завтра», «пт», «25.12» */
export function shortDue(due: string | null, hasTime: number | boolean, now: string): string {
  if (!due) return '';
  const delta = daysBetween(now, due);
  if (delta < 0) return '⚠️';
  if (delta === 0) return hasTime ? hhmm(due) : 'сегодня';
  if (delta === 1) return 'завтра' + (hasTime ? ' ' + hhmm(due) : '');
  if (delta < 7) return WD_SHORT[weekday(due)] + (hasTime ? ' ' + hhmm(due) : '');
  return ddmm(due);
}

/** Шпаргалка с датами на неделю вперёд — чтобы модель не ошибалась в «в пятницу». */
export function dateContext(now: string): string {
  const days = [];
  for (let i = 1; i <= 7; i++) {
    const d = addDays(now, i);
    days.push(`${WD_SHORT[weekday(d)]} ${ddmm(d)}`);
  }
  return `[сейчас: ${WD[weekday(now)]}, ${ddmm(now)}.${now.slice(0, 4)} ${hhmm(now)} | дальше: ${days.join(', ')}]`;
}

export function nextOccurrence(due: string, repeat: string): string | null {
  if (repeat === 'daily') return addDays(due, 1);
  if (repeat === 'weekly') return addDays(due, 7);
  if (repeat === 'weekdays') {
    let n = addDays(due, 1);
    while (weekday(n) >= 5) n = addDays(n, 1);
    return n;
  }
  if (repeat === 'monthly') {
    const y = +due.slice(0, 4), m = +due.slice(5, 7), d = +due.slice(8, 10);
    const ny = m === 12 ? y + 1 : y, nm = m === 12 ? 1 : m + 1;
    const last = new Date(Date.UTC(ny, nm, 0)).getUTCDate();
    return `${ny}-${String(nm).padStart(2, '0')}-${String(Math.min(d, last)).padStart(2, '0')} ${hhmm(due)}`;
  }
  return null;
}
