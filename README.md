# 🗂 Личный ассистент по задачам в Telegram

С ним переписываешься как с человеком: «завтра надо съездить за шуруповёртом, и в четверг в 18 напомни позвонить Саше».
Ассистент сам ведёт список задач, отвечает на «что у меня на неделе?», понимает «Саше позвонил» и пишет первым,
когда пора что-то сделать.

Работает на **Cloudflare Workers** (бесплатный тариф, 24/7, без сервера) + **Claude Sonnet 5.5**.

## Возможности

- 💬 **Свободный диалог**: несколько задач в одном сообщении, повторы («каждый будний день в 8:30»), переносы, вопросы.
- 📅 **Кнопки меню** «Сегодня / Неделя / Все задачи / Настройки» работают без ИИ, бесплатно и мгновенно.
- ☑️ **Одно нажатие = выполнено** прямо в списке, плюс кнопка «↩️ Вернуть».
- ⏰ **Напоминания** заранее (по умолчанию за 1 ч) и в момент срока, с кнопками ✅ / +15 мин / +1 ч / +3 ч / Завтра.
- ☀️ **Утренний план дня** в 9:00 (время настраивается).
- ↩️ **«Отменить»** под ответом, если ассистент понял не так.

## Устройство

| Файл | Что внутри |
|---|---|
| `src/index.ts` | вебхук Telegram, кнопки, cron-напоминания (каждую минуту) |
| `src/agent.ts` | Claude + инструменты (add / list / update / complete / delete task, настройки) |
| `src/tasks.ts` | работа с задачами в D1 (SQLite) |
| `src/ui.ts`, `src/tg.ts` | экраны, клавиатуры, отправка сообщений |
| `src/time.ts` | даты в часовом поясе пользователя |
| `schema.sql` | схема базы |

## Деплой

```bash
npm install
export CLOUDFLARE_API_TOKEN=...            # шаблон «Edit Cloudflare Workers» + права D1:Edit
npx wrangler d1 create task-agent           # id базы вписать в wrangler.toml
npx wrangler d1 execute task-agent --remote --file schema.sql
npx wrangler deploy
npx wrangler secret put BOT_TOKEN           # токен от @BotFather
npx wrangler secret put ANTHROPIC_API_KEY
npx wrangler secret put WEBHOOK_SECRET      # любая случайная строка
curl "https://<воркер>.workers.dev/setup?key=<WEBHOOK_SECRET>"   # вебхук, команды, описание бота
```

Настройки в `wrangler.toml`: `TZ_NAME`, `MODEL`, `EFFORT`, `ALLOWED_USERS` (кому можно пользоваться ботом).

## Проверки

```bash
npm test          # даты и повторы
npm run typecheck
```
