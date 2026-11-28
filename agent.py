"""Личный ассистент по задачам в Telegram на базе Claude.

С ним просто переписываешься: «завтра надо заехать за шинами, и в четверг напомни позвонить Саше».
Агент сам ведёт список задач (через инструменты), переспрашивает, если неясно,
и сам пишет первым: напоминания перед сроком, в момент срока и утренний план дня.
"""
import html
import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

import anthropic
import telebot
from telebot import types

# --- CONFIG (всё секретное — только через переменные окружения) ---
BOT_TOKEN = os.environ.get('BOT_TOKEN', '')
DB_FILE = os.environ.get('DB_FILE', 'agent.db')
TZ_NAME = os.environ.get('TZ_NAME', 'Europe/Warsaw')
TZ = ZoneInfo(TZ_NAME)
ALLOWED = {x.strip() for x in os.environ.get('ALLOWED_USERS', '').split(',') if x.strip()}
MODEL = os.environ.get('CLAUDE_MODEL', 'claude-opus-5-5')
EFFORT = os.environ.get('CLAUDE_EFFORT', 'low')
HISTORY_WINDOW = 60       # сколько последних сообщений диалога отдаём модели
MAX_TOOL_ROUNDS = 12
CHECK_EVERY_SEC = 30
DEFAULT_HOUR = 9          # задачи «на день» без времени
FMT = '%Y-%m-%d %H:%M'
WD = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье']
WD_SHORT = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
BETAS = ['server-side-fallback-2026-07-01', 'thinking-binding-controls-2026-08-01']

SYSTEM = f"""Ты — личный ассистент пользователя по задачам и делам в Telegram. Общаешься по-русски, на «ты», \
коротко и по-дружески, как толковый помощник, без канцелярита. Немного юмора уместно, воды — нет.

Твоя работа:
- Из сообщений пользователя вытаскивать задачи и сразу заносить их инструментом add_task. \
Одно сообщение может содержать несколько задач — заводи каждую.
- Срок определяй сам по текущей дате и времени, они приходят в начале каждого сообщения пользователя \
в квадратных скобках (часовой пояс {TZ_NAME}). «Завтра» без времени — это задача на день (без due_time). \
«Вечером» ≈ 19:00, «утром» ≈ 9:00, «днём» ≈ 13:00, «после работы» ≈ 18:30.
- Если срок совсем не ясен и он важен — можно завести задачу без срока и коротко спросить, когда. \
Не устраивай допрос: по мелочам решай сам.
- Повторяющиеся дела («каждый понедельник», «каждый день в 8») заводи с repeat.
- Когда пользователь говорит, что сделал что-то, — отмечай complete_task. Перенести/изменить — update_task. \
Чтобы найти id задачи, сначала смотри list_tasks.
- На вопросы «что у меня сегодня / на неделе / что горит» — смотри list_tasks и отвечай списком.
- Напоминания и утренний план бот присылает автоматически; в истории они видны как твои сообщения \
с пометкой [id N] — по ним понимай, о какой задаче речь, если пользователь отвечает на напоминание.
- По умолчанию напоминание приходит за default_remind_before_minutes из настроек и в момент срока; \
если пользователь просит «напомни в 17:00» — ставь due на 17:00 и remind_before_minutes=0.

Формат ответа: Telegram HTML — можно только <b>, <i>, <s>, <u>, <code>. Никакого Markdown (**, ##, -), \
никаких других тегов. Списки — с эмодзи или «•». Пользователю не показывай id задач и служебные пометки. \
После добавления задачи подтверждай одной-двумя строками: что записал и когда напомнишь."""

TOOLS = [
    {
        "name": "add_task",
        "description": "Добавить новую задачу в список пользователя.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Короткое название задачи, с заглавной буквы, без даты"},
                "due_date": {"type": "string", "description": "Дата срока YYYY-MM-DD. Не указывай, если срока нет."},
                "due_time": {"type": "string", "description": "Время HH:MM, если оно известно. Без времени — задача на весь день."},
                "remind_before_minutes": {"type": "integer", "description": "За сколько минут до срока напомнить. 0 — только в момент срока. Не указывай — возьмётся из настроек."},
                "repeat": {"type": "string", "enum": ["daily", "weekdays", "weekly", "monthly"], "description": "Повтор, если дело регулярное"},
                "notes": {"type": "string", "description": "Детали, если есть"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "list_tasks",
        "description": "Получить задачи пользователя. Возвращает id, название, срок, статус.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filter": {"type": "string", "enum": ["open", "today", "week", "overdue", "done", "all"],
                           "description": "open — все невыполненные (по умолчанию); today — просроченные и на сегодня; week — на 7 дней вперёд; done — недавно выполненные"},
            },
        },
    },
    {
        "name": "update_task",
        "description": "Изменить задачу: название, срок, напоминание, повтор, заметки. Чтобы убрать срок — clear_due=true.",
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "title": {"type": "string"},
                "due_date": {"type": "string", "description": "YYYY-MM-DD"},
                "due_time": {"type": "string", "description": "HH:MM; пустая строка — сделать задачей на весь день"},
                "clear_due": {"type": "boolean"},
                "remind_before_minutes": {"type": "integer"},
                "repeat": {"type": "string", "enum": ["none", "daily", "weekdays", "weekly", "monthly"]},
                "notes": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "complete_task",
        "description": "Отметить задачу выполненной. Повторяющаяся задача переносится на следующий раз.",
        "input_schema": {"type": "object", "properties": {"task_id": {"type": "integer"}}, "required": ["task_id"]},
    },
    {
        "name": "delete_task",
        "description": "Удалить задачу совсем (если пользователь передумал или задача ошибочная).",
        "input_schema": {"type": "object", "properties": {"task_id": {"type": "integer"}}, "required": ["task_id"]},
    },
    {
        "name": "get_settings",
        "description": "Текущие настройки напоминаний пользователя.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "update_settings",
        "description": "Изменить настройки: напоминание по умолчанию, утренний план (вкл/выкл и час).",
        "input_schema": {
            "type": "object",
            "properties": {
                "default_remind_before_minutes": {"type": "integer"},
                "morning_digest_enabled": {"type": "boolean"},
                "morning_digest_hour": {"type": "integer", "description": "0-23"},
            },
        },
    },
]

client = anthropic.Anthropic()  # ключ из ANTHROPIC_API_KEY
bot = telebot.TeleBot(BOT_TOKEN, parse_mode='HTML') if BOT_TOKEN else None
user_locks = defaultdict(threading.Lock)


# ============ БД ============
def db(sql, params=(), commit=False):
    with sqlite3.connect(DB_FILE, timeout=20) as conn:
        cur = conn.execute(sql, params)
        if commit:
            conn.commit()
            return cur.lastrowid
        return cur.fetchall()


def init_db():
    db("PRAGMA journal_mode=WAL;", commit=True)
    db('''CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, title TEXT NOT NULL,
            notes TEXT DEFAULT '', due TEXT, has_time INTEGER DEFAULT 0, lead_min INTEGER,
            repeat TEXT DEFAULT '', done INTEGER DEFAULT 0,
            pre_sent INTEGER DEFAULT 0, due_sent INTEGER DEFAULT 0,
            created_at TEXT, done_at TEXT)''', commit=True)
    db("CREATE INDEX IF NOT EXISTS idx_tasks_uid ON tasks(uid, done)", commit=True)
    db('''CREATE TABLE IF NOT EXISTS users (
            uid TEXT PRIMARY KEY, chat_id TEXT, lead_min INTEGER DEFAULT 60,
            digest INTEGER DEFAULT 1, digest_hour INTEGER DEFAULT 9, last_digest TEXT DEFAULT '')''', commit=True)
    db('''CREATE TABLE IF NOT EXISTS history (uid TEXT PRIMARY KEY, messages TEXT NOT NULL)''', commit=True)


def now_local():
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def get_user(uid, chat_id=None):
    uid = str(uid)
    r = db("SELECT chat_id, lead_min, digest, digest_hour, last_digest FROM users WHERE uid=?", (uid,))
    if not r:
        db("INSERT INTO users (uid, chat_id) VALUES (?, ?)", (uid, str(chat_id or uid)), commit=True)
        return get_user(uid)
    c, lead, dig, dh, ld = r[0]
    return {'chat_id': c, 'lead': lead, 'digest': dig, 'digest_hour': dh, 'last_digest': ld}


# ---- история диалога (только дописываем в конец) ----
def load_history(uid):
    r = db("SELECT messages FROM history WHERE uid=?", (str(uid),))
    return json.loads(r[0][0]) if r else []


def save_history(uid, msgs):
    msgs = msgs[-400:]  # в БД храним с запасом, модели отдаём окно
    db("INSERT INTO history (uid, messages) VALUES (?, ?) ON CONFLICT(uid) DO UPDATE SET messages=excluded.messages",
       (str(uid), json.dumps(msgs, ensure_ascii=False)), commit=True)


def append_history(uid, role, content):
    """Добавить сообщение в историю вне цикла агента (напоминание, нажатие кнопки)."""
    with user_locks[str(uid)]:
        h = load_history(uid)
        h.append({"role": role, "content": content})
        save_history(uid, h)


def window(msgs):
    """Последние HISTORY_WINDOW сообщений, начиная с обычного текстового сообщения пользователя."""
    start = max(0, len(msgs) - HISTORY_WINDOW)
    while start < len(msgs) and not (msgs[start]['role'] == 'user' and isinstance(msgs[start]['content'], str)):
        start += 1
    return msgs[start:]


# ============ ЗАДАЧИ ============
def fmt_due(due_s, has_time):
    if not due_s:
        return 'без срока'
    due = datetime.strptime(due_s, FMT)
    delta = (due.date() - now_local().date()).days
    day = {0: 'сегодня', 1: 'завтра', -1: 'вчера'}.get(delta)
    if day is None:
        day = f"{WD_SHORT[due.weekday()]} {due:%d.%m}" if 1 < delta < 7 else f"{due:%d.%m.%Y}"
    return f"{day} {due:%H:%M}" if has_time else day


def make_due(due_date, due_time):
    d = date.fromisoformat(due_date)
    if due_time:
        h, m = map(int, due_time.split(':'))
        return datetime(d.year, d.month, d.day, h, m), True
    return datetime(d.year, d.month, d.day, DEFAULT_HOUR, 0), False


def reminder_flags(due, has_time, lead):
    if not due:
        return 1, 1
    now = now_local()
    pre = 1 if (not has_time or not lead or due - timedelta(minutes=lead) <= now) else 0
    return pre, (1 if due <= now else 0)


def task_lead(uid, lead_min):
    return lead_min if lead_min is not None else get_user(uid)['lead']


def task_row_to_dict(r):
    tid, title, notes, due, has_time, lead, repeat, done = r
    d = {"id": tid, "title": title, "due": fmt_due(due, has_time)}
    if due:
        d["due_iso"] = due if has_time else due[:10]
        if not done and datetime.strptime(due, FMT) < now_local() and (has_time or due[:10] < now_local().strftime('%Y-%m-%d')):
            d["overdue"] = True
    if notes:
        d["notes"] = notes
    if repeat:
        d["repeat"] = repeat
    if lead is not None:
        d["remind_before_minutes"] = lead
    if done:
        d["done"] = True
    return d


def next_occurrence(due, repeat):
    if repeat == 'daily':
        return due + timedelta(days=1)
    if repeat == 'weekly':
        return due + timedelta(weeks=1)
    if repeat == 'weekdays':
        n = due + timedelta(days=1)
        while n.weekday() >= 5:
            n += timedelta(days=1)
        return n
    if repeat == 'monthly':
        m = due.month % 12 + 1
        y = due.year + (due.month == 12)
        for day in (due.day, 30, 29, 28):
            try:
                return due.replace(year=y, month=m, day=day)
            except ValueError:
                continue
    return None


def tool_add_task(uid, a):
    due, has_time = (make_due(a['due_date'], a.get('due_time')) if a.get('due_date') else (None, False))
    lead = a.get('remind_before_minutes')
    pre, due_f = reminder_flags(due, has_time, task_lead(uid, lead))
    tid = db("INSERT INTO tasks (uid, title, notes, due, has_time, lead_min, repeat, pre_sent, due_sent, created_at) "
             "VALUES (?,?,?,?,?,?,?,?,?,?)",
             (str(uid), a['title'][:200], a.get('notes', ''), due.strftime(FMT) if due else None, int(has_time),
              lead, a.get('repeat') or '', pre, due_f, now_local().strftime(FMT)), commit=True)
    return {"ok": True, "task": get_task_dict(uid, tid)}


def get_task_dict(uid, tid):
    r = db("SELECT id, title, notes, due, has_time, lead_min, repeat, done FROM tasks WHERE id=? AND uid=?", (tid, str(uid)))
    return task_row_to_dict(r[0]) if r else None


def tool_list_tasks(uid, a):
    f = a.get('filter', 'open')
    if f == 'done':
        rows = db("SELECT id, title, notes, due, has_time, lead_min, repeat, done FROM tasks "
                  "WHERE uid=? AND done=1 ORDER BY done_at DESC LIMIT 20", (str(uid),))
    else:
        q = "SELECT id, title, notes, due, has_time, lead_min, repeat, done FROM tasks WHERE uid=?"
        if f != 'all':
            q += " AND done=0"
        rows = db(q + " ORDER BY due IS NULL, due, id LIMIT 200", (str(uid),))
        end_today = now_local().replace(hour=23, minute=59).strftime(FMT)
        if f in ('today', 'overdue'):
            rows = [r for r in rows if r[3] and r[3] <= end_today]
            if f == 'overdue':
                rows = [r for r in rows if task_row_to_dict(r).get('overdue')]
        elif f == 'week':
            end_week = (now_local() + timedelta(days=7)).replace(hour=23, minute=59).strftime(FMT)
            rows = [r for r in rows if r[3] and r[3] <= end_week]
    return {"now": now_local().strftime(FMT), "count": len(rows), "tasks": [task_row_to_dict(r) for r in rows]}


def tool_update_task(uid, a):
    r = db("SELECT due, has_time, lead_min FROM tasks WHERE id=? AND uid=?", (a['task_id'], str(uid)))
    if not r:
        return {"ok": False, "error": "задача не найдена"}
    due_s, has_time, lead = r[0]
    due = datetime.strptime(due_s, FMT) if due_s else None
    sets, params = [], []
    if 'title' in a:
        sets.append("title=?"); params.append(a['title'][:200])
    if 'notes' in a:
        sets.append("notes=?"); params.append(a['notes'])
    if 'repeat' in a:
        sets.append("repeat=?"); params.append('' if a['repeat'] == 'none' else a['repeat'])
    if 'remind_before_minutes' in a:
        lead = a['remind_before_minutes']
        sets.append("lead_min=?"); params.append(lead)
    due_changed = False
    if a.get('clear_due'):
        due, has_time, due_changed = None, 0, True
    elif a.get('due_date') or 'due_time' in a:
        d = a.get('due_date') or (due.strftime('%Y-%m-%d') if due else now_local().strftime('%Y-%m-%d'))
        t = a['due_time'] if 'due_time' in a else (due.strftime('%H:%M') if due and has_time else None)
        due, has_time = make_due(d, t or None)
        due_changed = True
    if due_changed or 'remind_before_minutes' in a:
        pre, due_f = reminder_flags(due, has_time, task_lead(uid, lead))
        sets += ["due=?", "has_time=?", "pre_sent=?", "due_sent=?"]
        params += [due.strftime(FMT) if due else None, int(has_time), pre, due_f]
    if sets:
        db(f"UPDATE tasks SET {', '.join(sets)} WHERE id=? AND uid=?", (*params, a['task_id'], str(uid)), commit=True)
    return {"ok": True, "task": get_task_dict(uid, a['task_id'])}


def complete_task(uid, tid):
    r = db("SELECT due, has_time, lead_min, repeat FROM tasks WHERE id=? AND uid=? AND done=0", (tid, str(uid)))
    if not r:
        return {"ok": False, "error": "задача не найдена или уже выполнена"}
    due_s, has_time, lead, repeat = r[0]
    if repeat and due_s:
        due = datetime.strptime(due_s, FMT)
        nxt = next_occurrence(due, repeat)
        while nxt and nxt <= now_local():
            nxt = next_occurrence(nxt, repeat)
        pre, due_f = reminder_flags(nxt, has_time, task_lead(uid, lead))
        db("UPDATE tasks SET due=?, pre_sent=?, due_sent=? WHERE id=?", (nxt.strftime(FMT), pre, due_f, tid), commit=True)
        return {"ok": True, "repeating": True, "next": fmt_due(nxt.strftime(FMT), has_time)}
    db("UPDATE tasks SET done=1, done_at=? WHERE id=?", (now_local().strftime(FMT), tid), commit=True)
    left = db("SELECT COUNT(*) FROM tasks WHERE uid=? AND done=0", (str(uid),))[0][0]
    return {"ok": True, "open_tasks_left": left}


def tool_delete_task(uid, a):
    n = db("SELECT COUNT(*) FROM tasks WHERE id=? AND uid=?", (a['task_id'], str(uid)))[0][0]
    if not n:
        return {"ok": False, "error": "задача не найдена"}
    db("DELETE FROM tasks WHERE id=? AND uid=?", (a['task_id'], str(uid)), commit=True)
    return {"ok": True}


def tool_get_settings(uid, a):
    u = get_user(uid)
    return {"default_remind_before_minutes": u['lead'], "morning_digest_enabled": bool(u['digest']),
            "morning_digest_hour": u['digest_hour'], "timezone": TZ_NAME}


def tool_update_settings(uid, a):
    if 'default_remind_before_minutes' in a:
        db("UPDATE users SET lead_min=? WHERE uid=?", (max(0, a['default_remind_before_minutes']), str(uid)), commit=True)
    if 'morning_digest_enabled' in a:
        db("UPDATE users SET digest=? WHERE uid=?", (int(a['morning_digest_enabled']), str(uid)), commit=True)
    if 'morning_digest_hour' in a:
        db("UPDATE users SET digest_hour=? WHERE uid=?", (min(23, max(0, a['morning_digest_hour'])), str(uid)), commit=True)
    return tool_get_settings(uid, a)


TOOL_IMPL = {
    'add_task': tool_add_task,
    'list_tasks': tool_list_tasks,
    'update_task': tool_update_task,
    'complete_task': lambda uid, a: complete_task(uid, a['task_id']),
    'delete_task': tool_delete_task,
    'get_settings': tool_get_settings,
    'update_settings': tool_update_settings,
}


# ============ АГЕНТ ============
def run_agent(uid, user_text):
    uid = str(uid)
    with user_locks[uid]:
        hist = load_history(uid)
        now = now_local()
        hist.append({"role": "user", "content": f"[{WD[now.weekday()]}, {now:%d.%m.%Y %H:%M}]\n{user_text}"})
        reply_parts = []
        for _ in range(MAX_TOOL_ROUNDS):
            resp = client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=SYSTEM,
                tools=TOOLS,
                messages=window(hist),
                thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
                output_config={"effort": EFFORT},
                cache_control={"type": "ephemeral"},
                betas=BETAS,
                fallbacks="default",
            )
            hist.append({"role": "assistant", "content": [b.to_dict() for b in resp.content]})
            reply_parts += [b.text for b in resp.content if b.type == 'text' and b.text.strip()]

            if resp.stop_reason == 'refusal':
                reply_parts.append("Не могу с этим помочь 🙅")
                break
            if resp.stop_reason != 'tool_use':
                break
            results = []
            for b in resp.content:
                if b.type != 'tool_use':
                    continue
                try:
                    out = TOOL_IMPL[b.name](uid, dict(b.input))
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": json.dumps(out, ensure_ascii=False)})
                except Exception as e:
                    results.append({"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                    "content": f"Ошибка: {e}"})
            hist.append({"role": "user", "content": results})
        else:
            reply_parts.append("Что-то я запутался, попробуй переформулировать 🙏")
        save_history(uid, hist)
    return '\n\n'.join(reply_parts).strip() or '👌'


# ============ ОТПРАВКА ============
ALLOWED_TAGS = re.compile(r'</?(?:b|i|s|u|code)>')


def sanitize_html(text):
    """Экранируем всё, кроме разрешённых тегов, чтобы Telegram не ругался."""
    out, pos = [], 0
    for m in ALLOWED_TAGS.finditer(text):
        out.append(html.escape(text[pos:m.start()], quote=False))
        out.append(m.group(0))
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return ''.join(out)


def send(chat_id, text, **kw):
    for i in range(0, len(text), 4000):
        chunk = text[i:i + 4000]
        try:
            bot.send_message(chat_id, sanitize_html(chunk), **kw)
        except Exception as e:
            print(f"send html failed ({e}), sending plain")
            try:
                bot.send_message(chat_id, ALLOWED_TAGS.sub('', chunk), parse_mode=None, **kw)
            except Exception as e2:
                print(f"send failed: {e2}")


def task_kb(tid):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(types.InlineKeyboardButton('✅ Готово', callback_data=f'done:{tid}'),
           types.InlineKeyboardButton('⏰ +1 ч', callback_data=f'snz:{tid}'),
           types.InlineKeyboardButton('🌅 Завтра', callback_data=f'tmr:{tid}'))
    return kb


# ============ НАПОМИНАНИЯ ============
def notify(uid, chat_id, shown, for_history, tid=None):
    send(chat_id, shown, reply_markup=task_kb(tid) if tid else None)
    append_history(uid, 'assistant', for_history)


def digest_text(uid):
    tasks = tool_list_tasks(uid, {'filter': 'today'})['tasks']
    if not tasks:
        return None, None
    lines, hist_lines = [], []
    for t in tasks:
        when = t['due'].replace('сегодня', '').strip()
        mark = '⚠️ ' if t.get('overdue') else '• '
        lines.append(f"{mark}{html.escape(t['title'])}" + (f" — <i>{when}</i>" if when else ''))
        hist_lines.append(f"{mark}{t['title']} ({t['due']}) [id {t['id']}]")
    head = "☀️ <b>Доброе утро! План на сегодня:</b>\n\n"
    return head + '\n'.join(lines), "☀️ Утренний план на сегодня:\n" + '\n'.join(hist_lines)


def reminder_tick():
    now = now_local()
    users = {r[0]: r for r in db("SELECT uid, chat_id, lead_min, digest, digest_hour, last_digest FROM users")}
    rows = db("SELECT id, uid, title, due, has_time, lead_min, pre_sent, due_sent FROM tasks "
              "WHERE done=0 AND due IS NOT NULL AND (pre_sent=0 OR due_sent=0)")
    for tid, uid, title, due_s, has_time, lead_min, pre_sent, due_sent in rows:
        u = users.get(uid)
        if not u:
            continue
        _, chat_id, def_lead, digest_on, _, _ = u
        lead = def_lead if lead_min is None else lead_min
        due = datetime.strptime(due_s, FMT)
        t = html.escape(title)

        if not has_time:
            if not due_sent and now >= due:
                if not digest_on:
                    notify(uid, chat_id, f"📅 Сегодня: <b>{t}</b>", f"📅 Напоминание: сегодня — {title} [id {tid}]", tid)
                db("UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?", (tid,), commit=True)
            continue

        if not due_sent and now >= due:
            late = now - due > timedelta(minutes=10)
            head = '⚠️ Просрочено' if late else '🔔 Пора'
            notify(uid, chat_id, f"{head}: <b>{t}</b>\n🗓 {fmt_due(due_s, 1)}",
                   f"{head}: {title} (срок {fmt_due(due_s, 1)}) [id {tid}]", tid)
            db("UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?", (tid,), commit=True)
        elif not pre_sent and lead and now >= due - timedelta(minutes=lead):
            left = max(1, int((due - now).total_seconds() // 60))
            left_s = f"{left} мин" if left < 60 else (f"{left // 60} ч" if left < 1440 else f"{left // 1440} дн")
            notify(uid, chat_id, f"⏰ Через {left_s}: <b>{t}</b>\n🗓 {fmt_due(due_s, 1)}",
                   f"⏰ Напоминание: через {left_s} — {title} (срок {fmt_due(due_s, 1)}) [id {tid}]", tid)
            db("UPDATE tasks SET pre_sent=1 WHERE id=?", (tid,), commit=True)

    today = now.strftime('%Y-%m-%d')
    for uid, chat_id, _, digest_on, digest_hour, last_digest in users.values():
        if digest_on and now.hour >= digest_hour and last_digest != today:
            db("UPDATE users SET last_digest=? WHERE uid=?", (today, uid), commit=True)
            shown, hist = digest_text(uid)
            if shown:
                notify(uid, chat_id, shown, hist)


def reminder_loop():
    while True:
        try:
            reminder_tick()
        except Exception as e:
            print(f"reminder error: {e}")
        time.sleep(CHECK_EVERY_SEC)


# ============ TELEGRAM ============
def allowed(m_or_c):
    uid = str(m_or_c.from_user.id)
    return not ALLOWED or uid in ALLOWED


def register_handlers():
    @bot.message_handler(commands=['start'])
    def start(m):
        if not allowed(m):
            return bot.send_message(m.chat.id, f"⛔ Это личный ассистент. Твой ID: <code>{m.from_user.id}</code>")
        get_user(m.from_user.id, m.chat.id)
        bot.send_message(m.chat.id,
                         "👋 Привет! Я твой помощник по делам.\n\n"
                         "Просто пиши мне, как человеку:\n"
                         "• <i>завтра надо съездить купить шуруповёрт</i>\n"
                         "• <i>в пятницу в 18 забрать посылку и напомни за час</i>\n"
                         "• <i>каждый понедельник в 9 планёрка</i>\n"
                         "• <i>что у меня сегодня?</i>\n"
                         "• <i>посылку забрал</i>\n\n"
                         "Я веду список, напоминаю о сроках и каждое утро присылаю план дня.\n"
                         "/reset — забыть переписку (задачи останутся).",
                         reply_markup=types.ReplyKeyboardRemove())

    @bot.message_handler(commands=['reset'])
    def reset(m):
        if not allowed(m):
            return
        with user_locks[str(m.from_user.id)]:
            db("DELETE FROM history WHERE uid=?", (str(m.from_user.id),), commit=True)
        bot.send_message(m.chat.id, "🧹 Переписку забыл, задачи на месте.")

    @bot.message_handler(content_types=['text'])
    def on_text(m):
        if not allowed(m):
            return bot.send_message(m.chat.id, f"⛔ Это личный ассистент. Твой ID: <code>{m.from_user.id}</code>")
        get_user(m.from_user.id, m.chat.id)
        stop = threading.Event()

        def typing():
            while not stop.is_set():
                try:
                    bot.send_chat_action(m.chat.id, 'typing')
                except Exception:
                    pass
                stop.wait(4)
        threading.Thread(target=typing, daemon=True).start()
        try:
            reply = run_agent(m.from_user.id, m.text[:4000])
        except anthropic.RateLimitError:
            reply = "⏳ Слишком много запросов, повтори через минуту."
        except anthropic.APIStatusError as e:
            print(f"API error {e.status_code}: {e.message}")
            reply = "😵 Мозг временно недоступен, попробуй ещё раз чуть позже."
        except anthropic.APIConnectionError:
            reply = "📡 Нет связи с мозгом, попробуй ещё раз."
        finally:
            stop.set()
        send(m.chat.id, reply)

    @bot.message_handler(content_types=['voice', 'photo', 'sticker', 'document', 'video', 'audio'])
    def other(m):
        if allowed(m):
            bot.send_message(m.chat.id, "Пока понимаю только текст ✍️")

    @bot.callback_query_handler(func=lambda c: True)
    def on_button(c):
        if not allowed(c):
            return bot.answer_callback_query(c.id)
        uid = str(c.from_user.id)
        action, _, arg = c.data.partition(':')
        try:
            tid = int(arg)
        except ValueError:
            return bot.answer_callback_query(c.id)
        task = get_task_dict(uid, tid)
        if not task:
            return bot.answer_callback_query(c.id, 'Задача не найдена')
        title = html.escape(task['title'])
        if action == 'done':
            res = complete_task(uid, tid)
            if res.get('repeating'):
                text, note = f"✅ <s>{title}</s>\n🔁 Следующий раз: {res['next']}", f"выполнена, следующий раз {res['next']}"
            else:
                text, note = f"✅ <s>{title}</s> — сделано!", "выполнена"
            bot.answer_callback_query(c.id, '🔥 Красавчик!')
        else:
            now = now_local()
            if action == 'snz':
                nd = now + timedelta(hours=1)
                tool_update_task(uid, {'task_id': tid, 'due_date': nd.strftime('%Y-%m-%d'), 'due_time': nd.strftime('%H:%M')})
            else:
                tmr = (now + timedelta(days=1)).strftime('%Y-%m-%d')
                tool_update_task(uid, {'task_id': tid, 'due_date': tmr})
            new_due = get_task_dict(uid, tid)['due']
            text, note = f"⏰ <b>{title}</b>\nПеренёс на {new_due}", f"перенесена на {new_due}"
            bot.answer_callback_query(c.id, 'Перенёс')
        try:
            bot.edit_message_text(text, c.message.chat.id, c.message.message_id)
        except Exception:
            send(c.message.chat.id, text)
        append_history(uid, 'user', f"[кнопка под напоминанием: задача «{task['title']}» [id {tid}] {note}]")


if __name__ == '__main__':
    if not BOT_TOKEN:
        raise SystemExit("Нужен BOT_TOKEN")
    if not os.environ.get('ANTHROPIC_API_KEY'):
        raise SystemExit("Нужен ANTHROPIC_API_KEY")
    init_db()
    register_handlers()
    threading.Thread(target=reminder_loop, daemon=True).start()
    print(f"Агент запущен (модель {MODEL}, TZ {TZ_NAME})")
    bot.infinity_polling(skip_pending=True)
