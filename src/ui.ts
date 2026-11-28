import type { Env } from './index.ts';
import { btn, esc } from './tg.ts';
import { getUser, getTask, isOverdue, listTasks, type Task, type User } from './tasks.ts';
import { dayOf, addDays, fmtDue, hhmm, shortDue } from './time.ts';

export type Scope = 'today' | 'week' | 'all';
const SCOPE_TITLE: Record<Scope, string> = { today: '📅 Сегодня', week: '🗓 Неделя', all: '📋 Все задачи' };
const MAX_BUTTONS = 30;

const cut = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

/** Список задач: текст по группам + кнопка-галочка у каждой задачи. */
export async function listView(env: Env, uid: string, scope: Scope, now: string, header = '') {
  const filter = scope === 'today' ? 'today' : scope === 'week' ? 'week' : 'open';
  const tasks = await listTasks(env, uid, filter, now);
  const user = await getUser(env, uid);
  const today = dayOf(now), tomorrow = dayOf(addDays(now, 1));

  const groups: [string, Task[]][] = [
    ['⚠️ <b>Просрочено</b>', []], ['📅 <b>Сегодня</b>', []], ['🌅 <b>Завтра</b>', []],
    ['🗓 <b>Дальше</b>', []], ['📝 <b>Без срока</b>', []],
  ];
  for (const t of tasks) {
    if (!t.due) groups[4][1].push(t);
    else if (isOverdue(t, now)) groups[0][1].push(t);
    else if (dayOf(t.due) === today) groups[1][1].push(t);
    else if (dayOf(t.due) === tomorrow) groups[2][1].push(t);
    else groups[3][1].push(t);
  }

  const lines: string[] = [];
  for (const [title, items] of groups) {
    if (!items.length) continue;
    lines.push(title);
    for (const t of items) {
      let when = '';
      if (t.due && (title.includes('Дальше') || title.includes('Просрочено'))) when = fmtDue(t.due, t.has_time, now);
      else if (t.due && t.has_time) when = hhmm(t.due);
      lines.push(`• ${esc(t.title)}${when ? ` — <i>${when}</i>` : ''}${t.repeat ? ' 🔁' : ''}`);
    }
    lines.push('');
  }

  const tabs = (Object.keys(SCOPE_TITLE) as Scope[]).map((s) =>
    btn(s === scope ? `· ${SCOPE_TITLE[s].split(' ')[1]} ·` : SCOPE_TITLE[s], `v:${s}`));
  const kb: any[][] = [];
  for (const t of tasks.slice(0, MAX_BUTTONS)) {
    const sd = shortDue(t.due, t.has_time, now);
    kb.push([btn(`☐ ${cut(t.title, 30)}${sd ? ' · ' + sd : ''}`, `d:${t.id}:${scope}`)]);
  }
  if (user.undo_task) {
    const u = await getTask(env, uid, user.undo_task);
    if (u) kb.push([btn(`↩️ Вернуть «${cut(u.title, 24)}»`, `u:${scope}`)]);
  }
  kb.push(tabs);

  const count = tasks.length;
  let body: string;
  if (!count) {
    body = scope === 'today' ? '🎉 На сегодня всё чисто. Можно выдохнуть.'
      : scope === 'week' ? '🎉 На неделю ничего не запланировано.'
      : '🎉 Задач нет. Напиши мне что-нибудь, например:\n<i>завтра в 10 позвонить в банк</i>';
  } else {
    body = lines.join('\n').trim() + '\n\n<i>Нажми на задачу, чтобы отметить ✅</i>';
  }
  const title = `<b>${SCOPE_TITLE[scope]}</b>${count ? ` · ${count}` : ''}`;
  return { html: `${header}${title}\n━━━━━━━━━━━━━━\n${body}`, markup: { inline_keyboard: kb } };
}

export const LEAD_OPTIONS = [0, 15, 30, 60, 120, 1440];
export const HOUR_OPTIONS = [6, 7, 8, 9, 10, 11];

export function fmtLead(m: number) {
  if (!m) return 'только в момент срока';
  if (m < 60) return `за ${m} мин`;
  if (m < 1440) return `за ${m / 60} ч`;
  return `за ${m / 1440} дн`;
}

export function settingsView(u: User) {
  return {
    html: '⚙️ <b>Настройки</b>\n━━━━━━━━━━━━━━\nНажимай, чтобы переключить. Можно и словами: <i>«напоминай за полчаса»</i>.',
    markup: {
      inline_keyboard: [
        [btn(`⏰ Напоминать: ${fmtLead(u.lead_min)}`, 's:lead')],
        [btn(`${u.digest ? '✅' : '❌'} Утренний план дня`, 's:dig')],
        [btn(`🌅 План присылать в ${u.digest_hour}:00`, 's:hour')],
        [btn('🧹 Забыть переписку (задачи останутся)', 's:reset')],
      ],
    },
  };
}

export const reminderKb = (id: number) => ({
  inline_keyboard: [
    [btn('✅ Готово', `r:done:${id}`), btn('🌅 Завтра', `r:tmr:${id}`)],
    [btn('⏰ +15 мин', `r:15:${id}`), btn('⏰ +1 ч', `r:60:${id}`), btn('⏰ +3 ч', `r:180:${id}`)],
  ],
});

export function welcome() {
  return `👋 <b>Привет! Я твой помощник по делам.</b>

Пиши мне обычным языком, как человеку:
• <i>завтра надо съездить купить шуруповёрт</i>
• <i>в пятницу в 18 забрать посылку, напомни за час</i>
• <i>каждый понедельник в 9 планёрка</i>
• <i>что у меня на неделе?</i>
• <i>посылку забрал</i>

Я сам веду список, напоминаю о сроках, а каждое утро присылаю план дня.
Кнопки внизу открывают списки: там можно отмечать дела одним нажатием ✅`;
}

