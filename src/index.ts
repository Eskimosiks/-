import Anthropic from '@anthropic-ai/sdk';
import { runAgent, appendHistory } from './agent.ts';
import {
  completeTask, deleteTasks, getTask, getUser, snooze, toTomorrow, undoComplete, updateSettings, type Task,
} from './tasks.ts';
import { btn, editHtml, esc, mainKeyboard, MENU, sendHtml, sendModelText, tg } from './tg.ts';
import { fmtDue, nowLocal, toDate } from './time.ts';
import { HOUR_OPTIONS, LEAD_OPTIONS, listView, reminderKb, settingsView, welcome, type Scope } from './ui.ts';

export interface Env {
  DB: D1Database;
  BOT_TOKEN: string;
  ANTHROPIC_API_KEY: string;
  WEBHOOK_SECRET: string;
  TZ_NAME: string;
  MODEL: string;
  EFFORT: string;
  ALLOWED_USERS: string;
  TG_API?: string; // только для локальных тестов
}

const COMMANDS = [
  { command: 'today', description: '📅 Дела на сегодня' },
  { command: 'week', description: '🗓 Дела на неделю' },
  { command: 'list', description: '📋 Все задачи' },
  { command: 'settings', description: '⚙️ Настройки напоминаний' },
  { command: 'reset', description: '🧹 Забыть переписку' },
  { command: 'help', description: '❓ Как пользоваться' },
];

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);

    if (url.pathname === '/webhook' && req.method === 'POST') {
      if (req.headers.get('X-Telegram-Bot-Api-Secret-Token') !== env.WEBHOOK_SECRET) return new Response('forbidden', { status: 403 });
      const update: any = await req.json();
      // Telegram может прислать один и тот же апдейт повторно, обрабатываем один раз
      const ins = await env.DB.prepare('INSERT OR IGNORE INTO processed (update_id) VALUES (?)').bind(update.update_id).run();
      if (!ins.meta.changes) return new Response('dup');
      try {
        await handleUpdate(env, update);
      } catch (e: any) {
        console.log('update error', e?.stack ?? e);
      }
      return new Response('ok');
    }

    if (url.pathname === '/setup' && env.WEBHOOK_SECRET && url.searchParams.get('key') === env.WEBHOOK_SECRET) {
      const results = {
        webhook: await tg(env, 'setWebhook', {
          url: `${url.origin}/webhook`, secret_token: env.WEBHOOK_SECRET, max_connections: 1,
          allowed_updates: ['message', 'callback_query'], drop_pending_updates: true,
        }),
        commands: await tg(env, 'setMyCommands', { commands: COMMANDS }),
        description: await tg(env, 'setMyDescription', {
          description: '🗂 Личный помощник по делам.\n\nПиши задачи обычным языком: «завтра в 18 забрать посылку». ' +
            'Я веду список, напоминаю о сроках и каждое утро присылаю план дня.',
        }),
        short: await tg(env, 'setMyShortDescription', { short_description: 'Личный помощник по делам: список задач и напоминания' }),
      };
      return Response.json(results);
    }

    return new Response('Task agent is running ✅');
  },

  async scheduled(_ev: ScheduledEvent, env: Env): Promise<void> {
    await reminderTick(env);
  },
};

const allowed = (env: Env, uid: string) => {
  const list = (env.ALLOWED_USERS || '').split(',').map((s) => s.trim()).filter(Boolean);
  return !list.length || list.includes(uid);
};

async function handleUpdate(env: Env, update: any) {
  const now = nowLocal(env.TZ_NAME);
  if (update.message) return handleMessage(env, update.message, now);
  if (update.callback_query) return handleCallback(env, update.callback_query, now);
}

async function handleMessage(env: Env, m: any, now: string) {
  const uid = String(m.from.id), chat = m.chat.id;
  if (!allowed(env, uid)) {
    return sendHtml(env, chat, `⛔ Это личный ассистент.\nТвой ID: <code>${uid}</code>`);
  }
  await getUser(env, uid, chat);
  const text: string = (m.text ?? '').trim();
  if (!text) return sendHtml(env, chat, 'Пока понимаю только текст ✍️');

  const cmd = text.startsWith('/') ? text.split(/[\s@]/)[0].toLowerCase() : '';
  const view = async (scope: Scope) => {
    const v = await listView(env, uid, scope, now);
    return sendHtml(env, chat, v.html, v.markup);
  };

  if (cmd === '/start' || cmd === '/help') return sendHtml(env, chat, welcome(), mainKeyboard);
  if (cmd === '/today' || text === MENU.today) return view('today');
  if (cmd === '/week' || text === MENU.week) return view('week');
  if (cmd === '/list' || text === MENU.all) return view('all');
  if (cmd === '/settings' || text === MENU.settings) {
    const v = settingsView(await getUser(env, uid));
    return sendHtml(env, chat, v.html, v.markup);
  }
  if (cmd === '/reset') {
    await env.DB.prepare('DELETE FROM history WHERE uid=?').bind(uid).run();
    return sendHtml(env, chat, '🧹 Переписку забыл, задачи на месте.');
  }

  await tg(env, 'sendChatAction', { chat_id: chat, action: 'typing' });
  let reply: string, created: number[] = [];
  try {
    ({ text: reply, created } = await runAgent(env, uid, text.slice(0, 4000), now));
  } catch (e: any) {
    console.log('agent error', e?.status, e?.message);
    if (e instanceof Anthropic.RateLimitError) reply = '⏳ Слишком много запросов, повтори через минуту.';
    else if (e instanceof Anthropic.APIConnectionError) reply = '📡 Нет связи с мозгом, попробуй ещё раз.';
    else reply = '😵 Что-то сломалось, попробуй ещё раз чуть позже.';
  }
  const markup = created.length && created.length <= 8
    ? { inline_keyboard: [[btn(created.length > 1 ? '↩️ Отменить эти задачи' : '↩️ Отменить', `x:${created.join(',')}`)]] }
    : undefined;
  await sendModelText(env, chat, reply, markup);
}

async function handleCallback(env: Env, c: any, now: string) {
  const uid = String(c.from.id), chat = c.message?.chat?.id, msgId = c.message?.message_id;
  const answer = (text?: string) => tg(env, 'answerCallbackQuery', { callback_query_id: c.id, text });
  if (!allowed(env, uid) || !chat) return answer();
  const [kind, a, b] = String(c.data).split(':');

  const rerender = async (scope: Scope) => {
    const v = await listView(env, uid, scope, now);
    await editHtml(env, chat, msgId, v.html, v.markup);
  };

  try {
    // --- списки ---
    if (kind === 'v') {
      await answer();
      return rerender(a as Scope);
    }
    if (kind === 'd') {
      const r: any = await completeTask(env, uid, +a, now);
      await answer(r.repeating ? `🔁 ${r.title}: следующий раз ${r.next}` : `✅ ${r.title}`);
      await appendHistory(env, uid, 'user', `[нажата кнопка: задача «${r.title}» [id ${a}] отмечена выполненной]`);
      return rerender(b as Scope);
    }
    if (kind === 'u') {
      const t = await undoComplete(env, uid);
      await answer(t ? `↩️ Вернул: ${t.title}` : 'Нечего возвращать');
      if (t) await appendHistory(env, uid, 'user', `[нажата кнопка: задача «${t.title}» [id ${t.id}] снова не выполнена]`);
      return rerender(a as Scope);
    }

    // --- кнопки под напоминанием ---
    if (kind === 'r') {
      const id = +b;
      const t0 = await getTask(env, uid, id);
      if (!t0) return answer('Задача уже удалена');
      let html: string, note: string;
      if (a === 'done') {
        const r: any = await completeTask(env, uid, id, now);
        html = r.repeating ? `✅ <s>${esc(t0.title)}</s>\n🔁 Следующий раз: ${r.next}` : `✅ <s>${esc(t0.title)}</s> — сделано!`;
        note = 'отмечена выполненной';
        await answer('🔥 Красавчик!');
      } else {
        const t: Task = a === 'tmr' ? await toTomorrow(env, uid, id, now) : await snooze(env, uid, id, +a, now);
        const when = fmtDue(t.due, t.has_time, now);
        html = `⏰ <b>${esc(t.title)}</b>\nПеренёс на ${when}`;
        note = `перенесена на ${when}`;
        await answer('Перенёс');
      }
      await editHtml(env, chat, msgId, html);
      return appendHistory(env, uid, 'user', `[нажата кнопка под напоминанием: задача «${t0.title}» [id ${id}] ${note}]`);
    }

    // --- отмена только что созданных задач ---
    if (kind === 'x') {
      const ids = a.split(',').map(Number).filter(Boolean);
      const n = await deleteTasks(env, uid, ids);
      await answer(n ? 'Отменил' : 'Уже удалено');
      const old = c.message?.text ?? '';
      await tg(env, 'editMessageText', {
        chat_id: chat, message_id: msgId, text: `${old}\n\n↩️ Отменено`, entities: c.message?.entities,
        reply_markup: { inline_keyboard: [] },
      });
      return appendHistory(env, uid, 'user', `[нажата кнопка «Отменить»: только что созданные задачи [id ${ids.join(', ')}] удалены]`);
    }

    // --- настройки ---
    if (kind === 's') {
      const u = await getUser(env, uid);
      const cycle = (opts: number[], cur: number) => opts[(opts.indexOf(cur) + 1) % opts.length];
      if (a === 'lead') await updateSettings(env, uid, { default_remind_before_minutes: cycle(LEAD_OPTIONS, u.lead_min) });
      if (a === 'dig') await updateSettings(env, uid, { morning_digest_enabled: !u.digest });
      if (a === 'hour') await updateSettings(env, uid, { morning_digest_hour: cycle(HOUR_OPTIONS, u.digest_hour) });
      if (a === 'reset') {
        await env.DB.prepare('DELETE FROM history WHERE uid=?').bind(uid).run();
        return answer('🧹 Переписку забыл');
      }
      await answer('✅');
      const v = settingsView(await getUser(env, uid));
      return editHtml(env, chat, msgId, v.html, v.markup);
    }
    return answer();
  } catch (e: any) {
    return answer(`⚠️ ${e.message ?? 'ошибка'}`);
  }
}

// ================= НАПОМИНАНИЯ (cron каждую минуту) =================
async function notify(env: Env, uid: string, chatId: string, html: string, forHistory: string, markup?: any) {
  await sendHtml(env, chatId, html, markup);
  await appendHistory(env, uid, 'assistant', forHistory);
}

async function reminderTick(env: Env) {
  const now = nowLocal(env.TZ_NAME);
  const rows = (await env.DB.prepare(
    `SELECT t.*, u.chat_id, u.lead_min AS def_lead, u.digest FROM tasks t JOIN users u ON u.uid = t.uid
     WHERE t.done=0 AND t.due IS NOT NULL AND (t.pre_sent=0 OR t.due_sent=0) AND t.due <= ?`,
  ).bind(fmtAhead(now)).all<Task & { chat_id: string; def_lead: number; digest: number }>()).results;

  for (const t of rows) {
    const lead = t.lead_min ?? t.def_lead;
    const title = esc(t.title);
    if (!t.has_time) {
      if (!t.due_sent && t.due! <= now) {
        if (!t.digest) await notify(env, t.uid, t.chat_id, `📅 Сегодня: <b>${title}</b>`,
          `📅 Напоминание: сегодня — ${t.title} [id ${t.id}]`, reminderKb(t.id));
        await env.DB.prepare('UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?').bind(t.id).run();
      }
      continue;
    }
    const dueMs = toDate(t.due!).getTime(), nowMs = toDate(now).getTime();
    const when = fmtDue(t.due, 1, now);
    if (!t.due_sent && dueMs <= nowMs) {
      const head = nowMs - dueMs > 10 * 60000 ? '⚠️ Просрочено' : '🔔 Пора';
      await notify(env, t.uid, t.chat_id, `${head}: <b>${title}</b>\n🗓 ${when}`,
        `${head}: ${t.title} (срок ${when}) [id ${t.id}]`, reminderKb(t.id));
      await env.DB.prepare('UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?').bind(t.id).run();
    } else if (!t.pre_sent && lead && nowMs >= dueMs - lead * 60000) {
      const left = Math.max(1, Math.round((dueMs - nowMs) / 60000));
      const leftS = left < 60 ? `${left} мин` : left < 1440 ? `${Math.round(left / 60)} ч` : `${Math.round(left / 1440)} дн`;
      await notify(env, t.uid, t.chat_id, `⏰ Через ${leftS}: <b>${title}</b>\n🗓 ${when}`,
        `⏰ Напоминание: через ${leftS} — ${t.title} (срок ${when}) [id ${t.id}]`, reminderKb(t.id));
      await env.DB.prepare('UPDATE tasks SET pre_sent=1 WHERE id=?').bind(t.id).run();
    }
  }

  // Утренний план
  const today = now.slice(0, 10), hour = +now.slice(11, 13);
  const users = (await env.DB.prepare(
    'SELECT uid, chat_id FROM users WHERE digest=1 AND digest_hour<=? AND last_digest<>?',
  ).bind(hour, today).all<{ uid: string; chat_id: string }>()).results;
  for (const u of users) {
    await env.DB.prepare('UPDATE users SET last_digest=? WHERE uid=?').bind(today, u.uid).run();
    const v = await listView(env, u.uid, 'today', now, '☀️ <b>Доброе утро!</b> Вот план на день.\n\n');
    if (!v.html.includes('🎉')) {
      await notify(env, u.uid, u.chat_id, v.html, `☀️ Утренний план отправлен:\n${v.html.replace(/<[^>]+>/g, '')}`, v.markup);
    }
  }

  // Чистим журнал обработанных апдейтов
  if (now.endsWith(':00')) {
    await env.DB.prepare('DELETE FROM processed WHERE update_id < (SELECT MAX(update_id) - 1000 FROM processed)').run();
  }
}

/** Верхняя граница выборки: задачи со сроком в ближайшие сутки + запас (напоминания «за день»). */
function fmtAhead(now: string) {
  const d = new Date(toDate(now).getTime() + 2 * 86400000);
  return d.toISOString().slice(0, 16).replace('T', ' ');
}
