import type { Env } from './index.ts';
import { tg } from './tg.ts';

const MAX_SECONDS = 300;
const MAX_BYTES = 20 * 1024 * 1024; // лимит Telegram на скачивание ботом

function toBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

/** Распознать аудио (байты) через Whisper в Workers AI. */
export async function transcribeBytes(env: Env, buf: ArrayBuffer): Promise<string> {
  const out: any = await env.AI.run('@cf/openai/whisper-large-v3-turbo' as any, {
    audio: toBase64(buf),
    language: 'ru',
    vad_filter: true,
  } as any);
  return String(out?.text ?? '').trim();
}

/** Скачать голосовое из Telegram и распознать. */
export async function transcribeTelegram(env: Env, fileId: string, duration = 0): Promise<string> {
  if (duration > MAX_SECONDS) throw new Error('too_long');
  const f = await tg(env, 'getFile', { file_id: fileId });
  if (!f.ok) throw new Error('get_file_failed');
  const r = await fetch(`${env.TG_API || 'https://api.telegram.org'}/file/bot${env.BOT_TOKEN}/${f.result.file_path}`);
  if (!r.ok) throw new Error('download_failed');
  const buf = await r.arrayBuffer();
  if (buf.byteLength > MAX_BYTES) throw new Error('too_big');
  return transcribeBytes(env, buf);
}
