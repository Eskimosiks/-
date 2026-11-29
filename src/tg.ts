import type { Env } from './index.ts';

export type Markup = Record<string, unknown> | undefined;
export const btn = (text: string, data: string) => ({ text, callback_data: data });

export async function tg(env: Env, method: string, body: Record<string, unknown>): Promise<any> {
  const r = await fetch(`${env.TG_API || 'https://api.telegram.org'}/bot${env.BOT_TOKEN}/${method}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  const j: any = await r.json().catch(() => ({ ok: false, description: `HTTP ${r.status}` }));
  if (!j.ok && !String(j.description).includes('message is not modified')) console.log(`tg ${method}: ${j.description}`);
  return j;
}

const ALLOWED_TAGS = /<\/?(?:b|i|s|u|code|blockquote)(?: expandable)?>/g;
export const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

/** Экранирует всё, кроме разрешённых тегов. */
export function sanitize(text: string): string {
  let out = '', pos = 0;
  for (const m of text.matchAll(ALLOWED_TAGS)) {
    out += esc(text.slice(pos, m.index)) + m[0];
    pos = m.index! + m[0].length;
  }
  return out + esc(text.slice(pos));
}

/** Отправка уже готового HTML (наши шаблоны). */
export async function sendHtml(env: Env, chatId: string | number, html: string, markup?: Markup) {
  return tg(env, 'sendMessage', { chat_id: chatId, text: html, parse_mode: 'HTML', reply_markup: markup,
                                   link_preview_options: { is_disabled: true } });
}

/** Отправка текста модели: чистим HTML, режем на куски, при ошибке разметки шлём без неё. */
export async function sendModelText(env: Env, chatId: string | number, text: string, markup?: Markup) {
  const chunks: string[] = [];
  for (let i = 0; i < text.length; i += 3900) chunks.push(text.slice(i, i + 3900));
  for (let i = 0; i < chunks.length; i++) {
    const mk = i === chunks.length - 1 ? markup : undefined;
    const r = await sendHtml(env, chatId, sanitize(chunks[i]), mk);
    if (!r.ok) await tg(env, 'sendMessage', { chat_id: chatId, text: chunks[i].replace(ALLOWED_TAGS, ''), reply_markup: mk });
  }
}

export async function editHtml(env: Env, chatId: string | number, messageId: number, html: string, markup?: Markup) {
  return tg(env, 'editMessageText', { chat_id: chatId, message_id: messageId, text: html, parse_mode: 'HTML',
                                       reply_markup: markup ?? { inline_keyboard: [] } });
}

export const MENU = {
  today: '📅 Сегодня', week: '🗓 Неделя', all: '📋 Все задачи', settings: '⚙️ Настройки',
};

export const mainKeyboard = {
  keyboard: [[{ text: MENU.today }, { text: MENU.week }], [{ text: MENU.all }, { text: MENU.settings }]],
  resize_keyboard: true,
  is_persistent: true,
  input_field_placeholder: 'Напиши задачу или спроси что-нибудь…',
};
