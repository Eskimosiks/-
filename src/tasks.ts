import type { Env } from './index.ts';
import { addDays, dayOf, fmtDue, nextOccurrence, toDate } from './time.ts';

export const DEFAULT_HOUR = 9; // задача «на день» без времени

export interface Task {
  id: number; uid: string; title: string; notes: string; due: string | null; has_time: number;
  lead_min: number | null; repeat: string; done: number; pre_sent: number; due_sent: number; done_at: string | null;
}
export interface User {
  uid: string; chat_id: string; lead_min: number; digest: number; digest_hour: number; last_digest: string;
  undo_task: number | null; undo_due: string | null;
}

export async function getUser(env: Env, uid: string, chatId?: string | number): Promise<User> {
  await env.DB.prepare('INSERT OR IGNORE INTO users (uid, chat_id) VALUES (?, ?)').bind(uid, String(chatId ?? uid)).run();
  return (await env.DB.prepare('SELECT * FROM users WHERE uid=?').bind(uid).first<User>())!;
}

export async function getTask(env: Env, uid: string, id: number): Promise<Task | null> {
  return env.DB.prepare('SELECT * FROM tasks WHERE id=? AND uid=?').bind(id, uid).first<Task>();
}

export const isOverdue = (t: Pick<Task, 'due' | 'has_time' | 'done'>, now: string) =>
  !!t.due && !t.done && (t.has_time ? t.due < now : dayOf(t.due) < dayOf(now));

function reminderFlags(due: string | null, hasTime: boolean, lead: number, now: string): [number, number] {
  if (!due) return [1, 1];
  const pre = !hasTime || !lead || toDate(due).getTime() - lead * 60000 <= toDate(now).getTime() ? 1 : 0;
  return [pre, due <= now ? 1 : 0];
}

export function makeDue(date: string, time?: string | null): [string, boolean] {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error('due_date должна быть в формате YYYY-MM-DD');
  if (time) {
    const m = /^(\d{1,2}):(\d{2})$/.exec(time);
    if (!m || +m[1] > 23 || +m[2] > 59) throw new Error('due_time должно быть в формате HH:MM');
    return [`${date} ${m[1].padStart(2, '0')}:${m[2]}`, true];
  }
  return [`${date} ${String(DEFAULT_HOUR).padStart(2, '0')}:00`, false];
}

/** То, что видит модель про задачу. */
export function taskInfo(t: Task, now: string) {
  const d: Record<string, unknown> = { id: t.id, title: t.title, due: fmtDue(t.due, t.has_time, now) };
  if (t.due) d.due_iso = t.has_time ? t.due : dayOf(t.due);
  if (isOverdue(t, now)) d.overdue = true;
  if (t.notes) d.notes = t.notes;
  if (t.repeat) d.repeat = t.repeat;
  if (t.lead_min !== null) d.remind_before_minutes = t.lead_min;
  if (t.done) d.done = true;
  return d;
}

export interface AddArgs {
  title: string; due_date?: string; due_time?: string; remind_before_minutes?: number; repeat?: string; notes?: string;
}

export async function addTask(env: Env, uid: string, a: AddArgs, now: string): Promise<Task> {
  if (!a.title?.trim()) throw new Error('нужно название задачи');
  const [due, hasTime] = a.due_date ? makeDue(a.due_date, a.due_time) : [null, false];
  const user = await getUser(env, uid);
  const lead = a.remind_before_minutes ?? null;
  const [pre, dueF] = reminderFlags(due, hasTime, lead ?? user.lead_min, now);
  const r = await env.DB.prepare(
    `INSERT INTO tasks (uid, title, notes, due, has_time, lead_min, repeat, pre_sent, due_sent, created_at)
     VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING *`,
  ).bind(uid, a.title.trim().slice(0, 200), a.notes ?? '', due, +hasTime, lead, a.repeat ?? '', pre, dueF, now).first<Task>();
  return r!;
}

export type Filter = 'open' | 'today' | 'week' | 'overdue' | 'done' | 'all';

export async function listTasks(env: Env, uid: string, filter: Filter, now: string): Promise<Task[]> {
  if (filter === 'done') {
    return (await env.DB.prepare('SELECT * FROM tasks WHERE uid=? AND done=1 ORDER BY done_at DESC LIMIT 20')
      .bind(uid).all<Task>()).results;
  }
  let rows = (await env.DB.prepare(
    `SELECT * FROM tasks WHERE uid=? ${filter === 'all' ? '' : 'AND done=0'} ORDER BY due IS NULL, due, id LIMIT 300`,
  ).bind(uid).all<Task>()).results;
  const endToday = dayOf(now) + ' 23:59';
  if (filter === 'today') rows = rows.filter((t) => t.due && t.due <= endToday);
  if (filter === 'overdue') rows = rows.filter((t) => isOverdue(t, now));
  if (filter === 'week') rows = rows.filter((t) => t.due && t.due <= dayOf(addDays(now, 7)) + ' 23:59');
  return rows;
}

export interface UpdateArgs {
  task_id: number; title?: string; due_date?: string; due_time?: string; clear_due?: boolean;
  remind_before_minutes?: number; repeat?: string; notes?: string;
}

export async function updateTask(env: Env, uid: string, a: UpdateArgs, now: string): Promise<Task> {
  const t = await getTask(env, uid, a.task_id);
  if (!t) throw new Error('задача не найдена');
  let { due, has_time: hasTime, lead_min: lead } = t;
  const sets: string[] = [];
  const params: unknown[] = [];
  if (a.title !== undefined) { sets.push('title=?'); params.push(a.title.slice(0, 200)); }
  if (a.notes !== undefined) { sets.push('notes=?'); params.push(a.notes); }
  if (a.repeat !== undefined) { sets.push('repeat=?'); params.push(a.repeat === 'none' ? '' : a.repeat); }
  if (a.remind_before_minutes !== undefined) { lead = a.remind_before_minutes; sets.push('lead_min=?'); params.push(lead); }
  let dueChanged = false;
  if (a.clear_due) {
    due = null; hasTime = 0; dueChanged = true;
  } else if (a.due_date || a.due_time !== undefined) {
    const date = a.due_date ?? (due ? dayOf(due) : dayOf(now));
    const time = a.due_time !== undefined ? a.due_time : (due && hasTime ? due.slice(11, 16) : null);
    const [d, h] = makeDue(date, time || null);
    due = d; hasTime = +h; dueChanged = true;
  }
  if (dueChanged || a.remind_before_minutes !== undefined) {
    const user = await getUser(env, uid);
    const [pre, dueF] = reminderFlags(due, !!hasTime, lead ?? user.lead_min, now);
    sets.push('due=?', 'has_time=?', 'pre_sent=?', 'due_sent=?');
    params.push(due, hasTime, pre, dueF);
  }
  if (sets.length) {
    await env.DB.prepare(`UPDATE tasks SET ${sets.join(', ')} WHERE id=? AND uid=?`).bind(...params, t.id, uid).run();
  }
  return (await getTask(env, uid, t.id))!;
}

/** Сдвинуть срок на N минут от текущего момента (кнопки «+15 мин», «+1 ч»). */
export async function snooze(env: Env, uid: string, id: number, minutes: number, now: string) {
  const d = new Date(toDate(now).getTime() + minutes * 60000).toISOString();
  return updateTask(env, uid, { task_id: id, due_date: d.slice(0, 10), due_time: d.slice(11, 16) }, now);
}

export async function toTomorrow(env: Env, uid: string, id: number, now: string) {
  return updateTask(env, uid, { task_id: id, due_date: dayOf(addDays(now, 1)) }, now);
}

export async function completeTask(env: Env, uid: string, id: number, now: string) {
  const t = await getTask(env, uid, id);
  if (!t || t.done) throw new Error('задача не найдена или уже выполнена');
  await env.DB.prepare('UPDATE users SET undo_task=?, undo_due=? WHERE uid=?').bind(id, t.due, uid).run();
  if (t.repeat && t.due) {
    let next = nextOccurrence(t.due, t.repeat);
    while (next && next <= now) next = nextOccurrence(next, t.repeat);
    await env.DB.prepare('UPDATE tasks SET due=?, pre_sent=0, due_sent=0 WHERE id=?').bind(next, id).run();
    return { ok: true, title: t.title, repeating: true, next: fmtDue(next, t.has_time, now) };
  }
  await env.DB.prepare('UPDATE tasks SET done=1, done_at=? WHERE id=?').bind(now, id).run();
  const left = await env.DB.prepare('SELECT COUNT(*) AS n FROM tasks WHERE uid=? AND done=0').bind(uid).first<number>('n');
  return { ok: true, title: t.title, open_tasks_left: left };
}

/** Отмена последнего «выполнено». */
export async function undoComplete(env: Env, uid: string): Promise<Task | null> {
  const u = await getUser(env, uid);
  if (!u.undo_task) return null;
  await env.DB.prepare('UPDATE tasks SET done=0, done_at=NULL, due=?, pre_sent=1, due_sent=1 WHERE id=? AND uid=?')
    .bind(u.undo_due, u.undo_task, uid).run();
  await env.DB.prepare('UPDATE users SET undo_task=NULL, undo_due=NULL WHERE uid=?').bind(uid).run();
  return getTask(env, uid, u.undo_task);
}

export async function deleteTasks(env: Env, uid: string, ids: number[]): Promise<number> {
  if (!ids.length) return 0;
  const r = await env.DB.prepare(`DELETE FROM tasks WHERE uid=? AND id IN (${ids.map(() => '?').join(',')})`)
    .bind(uid, ...ids).run();
  return r.meta.changes ?? 0;
}

export async function updateSettings(env: Env, uid: string, a: Record<string, unknown>) {
  if (typeof a.default_remind_before_minutes === 'number')
    await env.DB.prepare('UPDATE users SET lead_min=? WHERE uid=?').bind(Math.max(0, a.default_remind_before_minutes), uid).run();
  if (typeof a.morning_digest_enabled === 'boolean')
    await env.DB.prepare('UPDATE users SET digest=? WHERE uid=?').bind(+a.morning_digest_enabled, uid).run();
  if (typeof a.morning_digest_hour === 'number')
    await env.DB.prepare('UPDATE users SET digest_hour=? WHERE uid=?').bind(Math.min(23, Math.max(0, a.morning_digest_hour)), uid).run();
  const u = await getUser(env, uid);
  return { default_remind_before_minutes: u.lead_min, morning_digest_enabled: !!u.digest,
           morning_digest_hour: u.digest_hour, timezone: env.TZ_NAME };
}
