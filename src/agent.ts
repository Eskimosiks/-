import Anthropic from '@anthropic-ai/sdk';
import type { Env } from './index.ts';
import { dateContext } from './time.ts';
import {
  addTask, completeTask, deleteTasks, listTasks, taskInfo, updateSettings, updateTask, getUser,
  type Filter,
} from './tasks.ts';

const HISTORY_WINDOW = 40;    // сколько последних сообщений отдаём модели
const HISTORY_STORE = 200;    // сколько храним
const MAX_ROUNDS = 8;

function systemPrompt(tz: string) {
  return `Ты — личный ассистент пользователя по задачам и делам в Telegram. Пиши по-русски, на «ты», \
коротко и по-дружески, как толковый помощник. Немного юмора можно, воды не надо.

Что делать:
- Вытаскивай задачи из сообщений и сразу заноси их через add_task. В одном сообщении может быть несколько задач: заведи каждую.
- Срок считай от даты в начале каждого сообщения пользователя: [сейчас: …] (часовой пояс ${tz}). \
Там же даты на неделю вперёд, бери их оттуда и не вычисляй сам. «Завтра» без времени — задача на весь день (без due_time). \
«Утром» ≈ 9:00, «днём» ≈ 13:00, «после работы» ≈ 18:30, «вечером» ≈ 19:00. Если сейчас за полночь, а человек пишет «завтра», \
скорее всего он имеет в виду день после того, как проснётся. Так и сделай и упомяни это одной фразой.
- Если срок неясен, но важен: заведи задачу без срока и коротко спроси. По мелочам не дёргай, решай сам.
- Регулярные дела («каждый понедельник», «каждый день в 8») заводи с repeat.
- «Сделал», «готово», «купил» → complete_task. «Перенеси», «измени» → update_task. «Удали», «не надо» → delete_task. \
Чтобы узнать id, сначала вызови list_tasks.
- «Что у меня сегодня / на неделе / что горит» → list_tasks, потом ответ коротким списком.
- Напоминания и утренний план бот присылает сам. В истории они выглядят как твои сообщения с пометкой [id N], \
а нажатия кнопок — как служебные пометки в квадратных скобках. По ним понимай контекст.
- Напоминание по умолчанию приходит заранее (default_remind_before_minutes в настройках) и в момент срока. \
«Напомни в 17:00» значит due 17:00 и remind_before_minutes=0. Настройки меняй через update_settings.
- У пользователя есть кнопки «Сегодня / Неделя / Все». Длинные списки без просьбы не вываливай.
- Сообщение с пометкой «(голосовое…)» распознано автоматически, в нём бывают ошибки. Восстанавливай смысл: \
«в 10 утра», а не «в 10 у тра». Если смысл непонятен, переспроси одной фразой.

КАК ОТВЕЧАТЬ. Ответы часто читают на смарт-часах, поэтому пиши очень коротко и опрятно:
- Главное в первой строке. Без вступлений, прощаний и пересказа запроса. Обычно 1–4 строки.
- Завёл одну задачу — ответь карточкой из двух строк:
✅ <b>Позвонить в банк</b>
завтра, 10:00 · напомню за 1 ч
- Завёл несколько задач — по строке на каждую: «✅ <b>Название</b> — завтра 10:00».
- Отметил выполненной: «✅ <s>Название</s>». Если что-то осталось на сегодня, добавь строку «На сегодня ещё: N».
- Перенёс: «⏰ <b>Название</b> → пт, 18:00».
- Список задач: по строке на задачу, время в <code></code>, например «<code>10:00</code>  Позвонить в банк». \
Задачи без времени — «<code>  •  </code>  Название». Группируй по дням, заголовок дня жирным. Не больше 8 строк. \
Если задач больше, напиши «…и ещё N — кнопка «Все»».
- Разметка: только Telegram HTML <b>, <i>, <s>, <code>, <blockquote>. Markdown (**, ##, «- ») не используй. \
Id задач и служебные пометки пользователю не показывай.`;
}

const TOOLS: Anthropic.Beta.BetaTool[] = [
  {
    name: 'add_task',
    description: 'Добавить новую задачу.',
    input_schema: {
      type: 'object',
      properties: {
        title: { type: 'string', description: 'Короткое название с заглавной буквы, без даты' },
        due_date: { type: 'string', description: 'YYYY-MM-DD; не указывай, если срока нет' },
        due_time: { type: 'string', description: 'HH:MM, если время известно; без него — задача на весь день' },
        remind_before_minutes: { type: 'integer', description: 'За сколько минут напомнить; 0 — только в момент срока; не указывай — из настроек' },
        repeat: { type: 'string', enum: ['daily', 'weekdays', 'weekly', 'monthly'] },
        notes: { type: 'string' },
      },
      required: ['title'],
    },
  },
  {
    name: 'list_tasks',
    description: 'Задачи пользователя (id, название, срок, статус).',
    input_schema: {
      type: 'object',
      properties: {
        filter: {
          type: 'string', enum: ['open', 'today', 'week', 'overdue', 'done', 'all'],
          description: 'open — все невыполненные (по умолчанию); today — просроченные и на сегодня; week — на 7 дней; done — недавно выполненные',
        },
      },
    },
  },
  {
    name: 'update_task',
    description: 'Изменить задачу. Убрать срок: clear_due=true. Сделать задачей на весь день: due_time="".',
    input_schema: {
      type: 'object',
      properties: {
        task_id: { type: 'integer' }, title: { type: 'string' },
        due_date: { type: 'string', description: 'YYYY-MM-DD' }, due_time: { type: 'string', description: 'HH:MM или ""' },
        clear_due: { type: 'boolean' }, remind_before_minutes: { type: 'integer' },
        repeat: { type: 'string', enum: ['none', 'daily', 'weekdays', 'weekly', 'monthly'] }, notes: { type: 'string' },
      },
      required: ['task_id'],
    },
  },
  {
    name: 'complete_task',
    description: 'Отметить выполненной. Повторяющаяся задача переедет на следующий раз.',
    input_schema: { type: 'object', properties: { task_id: { type: 'integer' } }, required: ['task_id'] },
  },
  {
    name: 'delete_task',
    description: 'Удалить задачу совсем.',
    input_schema: { type: 'object', properties: { task_id: { type: 'integer' } }, required: ['task_id'] },
  },
  {
    name: 'update_settings',
    description: 'Посмотреть или изменить настройки. Без аргументов просто возвращает текущие.',
    input_schema: {
      type: 'object',
      properties: {
        default_remind_before_minutes: { type: 'integer' },
        morning_digest_enabled: { type: 'boolean' },
        morning_digest_hour: { type: 'integer', description: '0-23' },
      },
    },
  },
];

type Msg = Anthropic.Beta.BetaMessageParam;

export async function loadHistory(env: Env, uid: string): Promise<Msg[]> {
  const r = await env.DB.prepare('SELECT messages FROM history WHERE uid=?').bind(uid).first<string>('messages');
  return r ? JSON.parse(r) : [];
}

export async function saveHistory(env: Env, uid: string, msgs: Msg[]) {
  await env.DB.prepare(
    'INSERT INTO history (uid, messages) VALUES (?, ?) ON CONFLICT(uid) DO UPDATE SET messages=excluded.messages',
  ).bind(uid, JSON.stringify(msgs.slice(-HISTORY_STORE))).run();
}

/** Дописать в историю сообщение вне диалога (напоминание бота или нажатие кнопки). */
export async function appendHistory(env: Env, uid: string, role: 'user' | 'assistant', text: string) {
  const h = await loadHistory(env, uid);
  h.push({ role, content: text });
  await saveHistory(env, uid, h);
}

/** Окно последних сообщений, начиная с обычного текстового сообщения пользователя. */
function window(msgs: Msg[]): Msg[] {
  let start = Math.max(0, msgs.length - HISTORY_WINDOW);
  while (start < msgs.length && !(msgs[start].role === 'user' && typeof msgs[start].content === 'string')) start++;
  return msgs.slice(start);
}

async function runTool(env: Env, uid: string, now: string, name: string, a: any, created: number[]) {
  switch (name) {
    case 'add_task': {
      const t = await addTask(env, uid, a, now);
      created.push(t.id);
      return { ok: true, task: taskInfo(t, now) };
    }
    case 'list_tasks': {
      const rows = await listTasks(env, uid, (a.filter ?? 'open') as Filter, now);
      return { count: rows.length, tasks: rows.map((t) => taskInfo(t, now)) };
    }
    case 'update_task':
      return { ok: true, task: taskInfo(await updateTask(env, uid, a, now), now) };
    case 'complete_task':
      return completeTask(env, uid, a.task_id, now);
    case 'delete_task':
      if (!(await deleteTasks(env, uid, [a.task_id]))) throw new Error('задача не найдена');
      return { ok: true };
    case 'update_settings':
      return updateSettings(env, uid, a ?? {});
    default:
      throw new Error(`неизвестный инструмент ${name}`);
  }
}

export async function runAgent(env: Env, uid: string, text: string, now: string) {
  const client = new Anthropic({ apiKey: env.ANTHROPIC_API_KEY });
  await getUser(env, uid);
  const hist = await loadHistory(env, uid);
  hist.push({ role: 'user', content: `${dateContext(now)}\n${text}` });
  const created: number[] = [];
  const replies: string[] = [];

  for (let round = 0; round < MAX_ROUNDS; round++) {
    const resp = await client.beta.messages.create({
      model: env.MODEL,
      max_tokens: 16000,
      system: systemPrompt(env.TZ_NAME),
      tools: TOOLS,
      messages: window(hist),
      // Окно истории сдвигается — блоки размышлений из обрезанной части просто отбрасываются, а не дают ошибку
      thinking: { type: 'adaptive', block_binding: { prefix_mismatch_behavior: 'drop_block' } } as any,
      output_config: { effort: (env.EFFORT || 'low') as any },
      cache_control: { type: 'ephemeral' },
      betas: ['server-side-fallback-2026-07-01', 'thinking-binding-controls-2026-08-01'],
      fallbacks: 'default',
    } as any) as Anthropic.Beta.BetaMessage;

    hist.push({ role: 'assistant', content: resp.content as any });
    for (const b of resp.content) if (b.type === 'text' && b.text.trim()) replies.push(b.text);

    if (resp.stop_reason === 'refusal') { replies.push('Тут помочь не смогу 🙅'); break; }
    if (resp.stop_reason !== 'tool_use') break;

    const results: Anthropic.Beta.BetaToolResultBlockParam[] = [];
    for (const b of resp.content) {
      if (b.type !== 'tool_use') continue;
      try {
        const out = await runTool(env, uid, now, b.name, b.input, created);
        results.push({ type: 'tool_result', tool_use_id: b.id, content: JSON.stringify(out) });
      } catch (e: any) {
        results.push({ type: 'tool_result', tool_use_id: b.id, is_error: true, content: `Ошибка: ${e.message ?? e}` });
      }
    }
    hist.push({ role: 'user', content: results });
    if (round === MAX_ROUNDS - 1) replies.push('Что-то я запутался 🙏 Переформулируй, пожалуйста.');
  }

  await saveHistory(env, uid, hist);
  return { text: replies.join('\n\n').trim() || '👌', created };
}
