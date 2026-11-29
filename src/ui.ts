import type { Env } from './index.ts';
import { btn, esc } from './tg.ts';
import { getTask, getUser, isOverdue, listTasks, type Task, type User } from './tasks.ts';
import { addDays, dayOf, daysBetween, ddmm, fmtDue, hhmm, weekday, WD_SHORT } from './time.ts';

export type Scope = 'today' | 'week' | 'all';
const PAGE = 10;
const MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
const WD_FULL = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
const TAB: Record<Scope, string> = { today: 'Сегодня', week: 'Неделя', all: 'Все' };

const cut = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + '…' : s);
const cap = (s: string) => s[0].toUpperCase() + s.slice(1);
const humanDate = (d: string) => `${+d.slice(8, 10)} ${MONTHS[+d.slice(5, 7) - 1]}`;

/** Строка задачи: время моноширинным столбиком, чтобы всё ровно выстраивалось. */
function line(t: Task, now: string, withDate = false): string {
  let left: string;
  if (withDate && t.due) left = t.has_time ? `${ddmm(t.due)} ${hhmm(t.due)}` : ddmm(t.due);
  else left = t.due && t.has_time ? hhmm(t.due) : '  •  ';
  return `<code>${left}</code>  ${esc(t.title)}${t.repeat ? ' 🔁' : ''}`;
}

function dayHeader(d: string, now: string): string {
  const delta = daysBetween(now, d);
  if (delta === 0) return '<b>Сегодня</b>';
  if (delta === 1) return `<b>Завтра</b> · ${WD_SHORT[weekday(d)]}, ${humanDate(d)}`;
  return `<b>${cap(WD_FULL[weekday(d)])}</b> · ${humanDate(d)}`;
}

/** Порядок показа: просроченные → по дням → без срока. */
function ordered(tasks: Task[], now: string): Task[] {
  const over = tasks.filter((t) => isOverdue(t, now));
  const dated = tasks.filter((t) => t.due && !isOverdue(t, now));
  const nodue = tasks.filter((t) => !t.due);
  return [...over, ...dated, ...nodue];
}

function render(tasks: Task[], now: string, scope: Scope): string {
  const out: string[] = [];
  const over = tasks.filter((t) => isOverdue(t, now));
  const dated = tasks.filter((t) => t.due && !isOverdue(t, now));
  const nodue = tasks.filter((t) => !t.due);

  if (over.length) {
    out.push('⚠️ <b>Просрочено</b>');
    for (const t of over) out.push(line(t, now, true));
    out.push('');
  }
  const far = dated.filter((t) => daysBetween(now, t.due!) > 7);
  const near = dated.filter((t) => daysBetween(now, t.due!) <= 7);
  let curDay = '';
  for (const t of near) {
    const d = dayOf(t.due!);
    if (d !== curDay) {
      if (curDay) out.push('');
      // на экране «Сегодня» заголовок дня не нужен
      if (!(scope === 'today' && d === dayOf(now))) out.push(dayHeader(d, now));
      curDay = d;
    }
    out.push(line(t, now));
  }
  if (near.length) out.push('');
  if (far.length) {
    out.push('<b>Позже</b>');
    for (const t of far) out.push(line(t, now, true));
    out.push('');
  }
  if (nodue.length) {
    const body = nodue.map((t) => `•  ${esc(t.title)}`).join('\n');
    out.push(`📝 <b>Без срока</b> · ${nodue.length}`);
    out.push(nodue.length > 3 ? `<blockquote expandable>${body}</blockquote>` : body);
  }
  return out.join('\n').trim();
}

export interface ViewOpts { page?: number; check?: boolean; header?: string }

/**
 * Экран со списком. Обычный режим — чистый текст + вкладки.
 * Режим «Отметить» — каждая задача превращается в кнопку-галочку.
 */
export async function listView(env: Env, uid: string, scope: Scope, now: string, o: ViewOpts = {}) {
  const filter = scope === 'today' ? 'today' : scope === 'week' ? 'week' : 'open';
  const all = ordered(await listTasks(env, uid, filter, now), now);
  const pages = Math.max(1, Math.ceil(all.length / PAGE));
  const page = Math.min(Math.max(0, o.page ?? 0), pages - 1);
  const tasks = all.slice(page * PAGE, page * PAGE + PAGE);

  let title: string;
  if (scope === 'today') title = `📅 <b>Сегодня</b> · ${WD_SHORT[weekday(now)]}, ${humanDate(now)}`;
  else if (scope === 'week') title = `🗓 <b>Неделя</b> · ${ddmm(now)}–${ddmm(addDays(now, 7))}`;
  else title = `📋 <b>Все задачи</b>${all.length ? ` · ${all.length}` : ''}`;

  let body: string;
  if (!all.length) {
    body = scope === 'today' ? 'На сегодня пусто 🎉\nМожно выдохнуть.'
      : scope === 'week' ? 'На неделю ничего не запланировано 🎉'
      : 'Задач нет 🎉\nНапиши или надиктуй, например:\n<i>«завтра в 10 позвонить в банк»</i>';
  } else {
    body = render(tasks, now, scope);
  }

  // Подвал «Сегодня»: что дальше
  let footer = '';
  if (scope === 'today') {
    const open = await listTasks(env, uid, 'open', now);
    const tmr = open.filter((t) => t.due && daysBetween(now, t.due) === 1).length;
    const week = open.filter((t) => t.due && daysBetween(now, t.due) > 0 && daysBetween(now, t.due) <= 7).length;
    if (tmr || week) footer = `\n\n<i>Завтра: ${tmr} · на неделе: ${week}</i>`;
  }
  if (pages > 1) footer += `\n\n<i>Страница ${page + 1} из ${pages}</i>`;

  const kb: any[][] = [];
  if (o.check) {
    for (const t of tasks) {
      const when = t.due && t.has_time && !isOverdue(t, now) && scope !== 'all' ? hhmm(t.due) + ' ' : '';
      kb.push([btn(`☐  ${when}${cut(t.title, 34)}`, `d:${t.id}:${scope}:${page}`)]);
    }
    kb.push([btn('← Готово', `v:${scope}:${page}`)]);
  } else {
    if (tasks.length) kb.push([btn('✅ Отметить сделанное', `c:${scope}:${page}`)]);
    if (pages > 1) {
      kb.push([
        btn(page > 0 ? '◀' : '·', page > 0 ? `v:${scope}:${page - 1}` : 'noop'),
        btn(`${page + 1}/${pages}`, 'noop'),
        btn(page < pages - 1 ? '▶' : '·', page < pages - 1 ? `v:${scope}:${page + 1}` : 'noop'),
      ]);
    }
    kb.push((Object.keys(TAB) as Scope[]).map((s) => btn(s === scope ? `• ${TAB[s]} •` : TAB[s], `v:${s}:0`)));
  }
  const user = await getUser(env, uid);
  if (user.undo_task) {
    const u = await getTask(env, uid, user.undo_task);
    if (u) kb.push([btn(`↩️ Вернуть «${cut(u.title, 22)}»`, `u:${scope}:${page}:${o.check ? 1 : 0}`)]);
  }

  return { html: `${o.header ?? ''}${title}\n\n${body}${footer}`, markup: { inline_keyboard: kb }, count: all.length };
}

export const LEAD_OPTIONS = [0, 15, 30, 60, 120, 1440];
export const HOUR_OPTIONS = [6, 7, 8, 9, 10, 11];

export function fmtLead(m: number) {
  if (!m) return 'только в срок';
  if (m < 60) return `за ${m} мин`;
  if (m < 1440) return `за ${m / 60} ч`;
  return `за ${m / 1440} дн`;
}

export function settingsView(u: User) {
  return {
    html: '⚙️ <b>Настройки</b>\n\nНажимай, чтобы переключить.\nМожно и словами: <i>«напоминай за полчаса»</i>.',
    markup: {
      inline_keyboard: [
        [btn(`⏰ Напоминать ${fmtLead(u.lead_min)}`, 's:lead')],
        [btn(`${u.digest ? '✅' : '❌'} Утренний план`, 's:dig'), btn(`🌅 в ${u.digest_hour}:00`, 's:hour')],
        [btn('🧹 Забыть переписку', 's:reset')],
      ],
    },
  };
}

/** Короткие кнопки под напоминанием — помещаются даже на часах. */
export const reminderKb = (id: number) => ({
  inline_keyboard: [[btn('✅', `r:done:${id}`), btn('+15 м', `r:15:${id}`), btn('+1 ч', `r:60:${id}`), btn('Завтра', `r:tmr:${id}`)]],
});

/** Текст напоминания: главное — в первой строке (её видно в уведомлении на часах). */
export function reminderText(kind: 'pre' | 'due' | 'late' | 'day', t: Task, now: string, leftS = '') {
  const title = `<b>${esc(t.title)}</b>`;
  if (kind === 'day') return `📅 ${title}\nсегодня`;
  const at = hhmm(t.due!);
  if (kind === 'pre') return `⏰ ${title}\nчерез ${leftS} · в ${at}`;
  if (kind === 'due') return `🔔 ${title}\nсейчас · ${at}`;
  return `⚠️ ${title}\nпросрочено · ${fmtDue(t.due, 1, now)}`;
}

export function welcome() {
  return `👋 <b>Привет! Я твой помощник по делам.</b>

Пиши или <b>надиктуй голосом</b> — можно прямо с часов 🎙

<i>«завтра в 10 позвонить в банк»</i>
<i>«каждый понедельник в 9 планёрка»</i>
<i>«что у меня сегодня?»</i>
<i>«посылку забрал»</i>

Напомню заранее и в срок, утром пришлю план дня.
Внизу — кнопки со списками.`;
}
