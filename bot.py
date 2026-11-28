"""Telegram-помощник по задачам.

Пишешь боту обычным текстом: «завтра в 18 забрать посылку» — он сохраняет задачу,
показывает список и напоминает заранее и в момент срока. Каждое утро присылает план на день.
"""
import html
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import telebot
from telebot import types

from task_parser import parse_task, DEFAULT_HOUR

# --- CONFIG (через переменные окружения, токен в коде не храним) ---
TOKEN = os.environ.get('BOT_TOKEN', '')
DB_FILE = os.environ.get('DB_FILE', 'tasks.db')
TZ = ZoneInfo(os.environ.get('TZ_NAME', 'Europe/Warsaw'))
# Через запятую id тех, кому можно пользоваться ботом. Пусто — всем.
ALLOWED = {x.strip() for x in os.environ.get('ALLOWED_USERS', '').split(',') if x.strip()}
CHECK_EVERY_SEC = 30
LEAD_OPTIONS = [0, 15, 30, 60, 180, 1440]  # за сколько минут напоминать заранее
DIGEST_HOURS = [7, 8, 9, 10]
FMT = '%Y-%m-%d %H:%M'
WD_SHORT = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']

BTN_ALL, BTN_TODAY, BTN_DONE, BTN_SET, BTN_HELP = '📋 Все задачи', '📅 Сегодня', '✅ Выполненные', '⚙️ Настройки', '❓ Помощь'
MENU_BUTTONS = {BTN_ALL, BTN_TODAY, BTN_DONE, BTN_SET, BTN_HELP}

HELP = (
    "🗂 <b>Твой помощник по задачам</b>\n\n"
    "Просто напиши задачу — я сам пойму срок:\n"
    "• <code>завтра съездить купить шуруповёрт</code>\n"
    "• <code>в пятницу в 18:00 забрать посылку</code>\n"
    "• <code>позвонить маме через 2 часа</code>\n"
    "• <code>25.12 купить подарки</code>\n"
    "• <code>вечером постирать</code>\n"
    "• <code>прочитать книгу</code> — без срока\n\n"
    "Можно несколько задач сразу — каждая с новой строки.\n\n"
    "⏰ Напомню заранее и в момент срока, а каждое утро пришлю план на день."
)

bot = telebot.TeleBot(TOKEN, parse_mode='HTML') if TOKEN else None


# --- БД ---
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
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            title TEXT NOT NULL,
            due TEXT,
            has_time INTEGER DEFAULT 0,
            done INTEGER DEFAULT 0,
            pre_sent INTEGER DEFAULT 0,
            due_sent INTEGER DEFAULT 0,
            created_at TEXT,
            done_at TEXT)''', commit=True)
    db("CREATE INDEX IF NOT EXISTS idx_tasks_uid ON tasks(uid, done)", commit=True)
    db('''CREATE TABLE IF NOT EXISTS users (
            uid TEXT PRIMARY KEY,
            chat_id TEXT,
            lead_min INTEGER DEFAULT 60,
            digest INTEGER DEFAULT 1,
            digest_hour INTEGER DEFAULT 9,
            last_digest TEXT DEFAULT '',
            mode TEXT DEFAULT '')''', commit=True)


def now_local():
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def get_user(uid, chat_id=None):
    uid = str(uid)
    row = db("SELECT lead_min, digest, digest_hour, last_digest, mode FROM users WHERE uid=?", (uid,))
    if not row:
        db("INSERT INTO users (uid, chat_id) VALUES (?, ?)", (uid, str(chat_id or uid)), commit=True)
        return get_user(uid, chat_id)
    lead, dig, dig_h, last_d, mode = row[0]
    return {'lead': lead, 'digest': dig, 'digest_hour': dig_h, 'last_digest': last_d, 'mode': mode or ''}


def set_mode(uid, mode=''):
    db("UPDATE users SET mode=? WHERE uid=?", (mode, str(uid)), commit=True)


def get_task(uid, tid):
    r = db("SELECT id, title, due, has_time, done FROM tasks WHERE id=? AND uid=?", (tid, str(uid)))
    return r[0] if r else None


def flags_for(due, has_time, lead):
    """Какие напоминания уже не имеют смысла (время прошло)."""
    if not due:
        return 1, 1
    now = now_local()
    pre = 1 if (not has_time or lead == 0 or due - timedelta(minutes=lead) <= now) else 0
    due_f = 1 if due <= now else 0
    return pre, due_f


def add_task(uid, title, due, has_time):
    lead = get_user(uid)['lead']
    pre, due_f = flags_for(due, has_time, lead)
    return db("INSERT INTO tasks (uid, title, due, has_time, pre_sent, due_sent, created_at) VALUES (?,?,?,?,?,?,?)",
              (str(uid), title, due.strftime(FMT) if due else None, int(has_time), pre, due_f,
               now_local().strftime(FMT)), commit=True)


def set_due(uid, tid, due, has_time):
    lead = get_user(uid)['lead']
    pre, due_f = flags_for(due, has_time, lead)
    db("UPDATE tasks SET due=?, has_time=?, pre_sent=?, due_sent=? WHERE id=? AND uid=?",
       (due.strftime(FMT) if due else None, int(has_time), pre, due_f, tid, str(uid)), commit=True)


# --- ФОРМАТИРОВАНИЕ ---
def esc(s):
    return html.escape(s or '')


def fmt_due(due_str, has_time):
    if not due_str:
        return ''
    due = datetime.strptime(due_str, FMT)
    today = now_local().date()
    delta = (due.date() - today).days
    if delta == 0:
        day = 'сегодня'
    elif delta == 1:
        day = 'завтра'
    elif delta == -1:
        day = 'вчера'
    elif 1 < delta < 7:
        day = f"{WD_SHORT[due.weekday()]} {due:%d.%m}"
    else:
        day = f"{due:%d.%m}" + (f".{due:%y}" if due.year != today.year else '')
    return f"{day} {due:%H:%M}" if has_time else day


def fmt_lead(m):
    if m == 0:
        return 'выкл'
    if m < 60:
        return f'{m} мин'
    if m < 1440:
        return f'{m // 60} ч'
    return f'{m // 1440} дн'


def main_kb():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add(BTN_ALL, BTN_TODAY, BTN_DONE, BTN_SET)
    kb.add(BTN_HELP)
    return kb


def task_actions_kb(tid, with_back=False):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(types.InlineKeyboardButton('✅ Готово', callback_data=f'done:{tid}'),
           types.InlineKeyboardButton('⏰ +1 ч', callback_data=f'snz:{tid}'),
           types.InlineKeyboardButton('🌅 Завтра', callback_data=f'tmr:{tid}'))
    kb.add(types.InlineKeyboardButton('📅 Срок', callback_data=f'edit:{tid}'),
           types.InlineKeyboardButton('🗑 Удалить', callback_data=f'del:{tid}'))
    if with_back:
        kb.add(types.InlineKeyboardButton('← К списку', callback_data='list:all'))
    return kb


def task_card_text(t):
    tid, title, due, has_time, done = t
    lines = [f"{'✅' if done else '📌'} <b>{esc(title)}</b>"]
    if due:
        overdue = not done and datetime.strptime(due, FMT) < now_local()
        lines.append(f"{'⚠️ просрочено: ' if overdue else '🗓 '}{fmt_due(due, has_time)}")
    else:
        lines.append('📝 без срока')
    return '\n'.join(lines)


def build_list(uid, only_today=False):
    rows = db("SELECT id, title, due, has_time FROM tasks WHERE uid=? AND done=0 "
              "ORDER BY due IS NULL, due, id", (str(uid),))
    now = now_local()
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    groups = {'overdue': [], 'today': [], 'tomorrow': [], 'later': [], 'nodue': []}
    for r in rows:
        if not r[2]:
            groups['nodue'].append(r)
            continue
        d = datetime.strptime(r[2], FMT)
        if d.date() < today or (r[3] and d < now):
            groups['overdue'].append(r)
        elif d.date() == today:
            groups['today'].append(r)
        elif d.date() == tomorrow:
            groups['tomorrow'].append(r)
        else:
            groups['later'].append(r)

    titles = [('overdue', '⚠️ <b>Просрочено</b>'), ('today', '📅 <b>Сегодня</b>'),
              ('tomorrow', '🌅 <b>Завтра</b>'), ('later', '🗓 <b>Позже</b>'), ('nodue', '📝 <b>Без срока</b>')]
    if only_today:
        titles = titles[:2]

    text, ordered, n = [], [], 0
    for key, header in titles:
        if not groups[key]:
            continue
        text.append(header)
        for tid, title, due, has_time in groups[key]:
            n += 1
            ordered.append(tid)
            when = ''
            if due and key in ('overdue', 'later'):
                when = f" — <i>{fmt_due(due, has_time)}</i>"
            elif due and has_time:
                when = f" — <i>{datetime.strptime(due, FMT):%H:%M}</i>"
            text.append(f"{n}. {esc(title)}{when}")
        text.append('')

    if not ordered:
        return ("🎉 На сегодня задач нет." if only_today else "🎉 Задач нет. Напиши что-нибудь, например:\n"
                "<code>завтра в 10 позвонить в банк</code>"), None

    header = '📅 <b>ПЛАН НА СЕГОДНЯ</b>' if only_today else '📋 <b>ТВОИ ЗАДАЧИ</b>'
    body = header + '\n━━━━━━━━━━━━━━\n' + '\n'.join(text).rstrip() + '\n\n<i>Нажми номер, чтобы открыть задачу</i>'
    kb = types.InlineKeyboardMarkup(row_width=5)
    kb.add(*(types.InlineKeyboardButton(str(i + 1), callback_data=f'card:{tid}')
             for i, tid in enumerate(ordered[:40])))
    return body, kb


def settings_view(uid):
    u = get_user(uid)
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(types.InlineKeyboardButton(f"⏰ Напоминать заранее: {fmt_lead(u['lead'])}", callback_data='set:lead'),
           types.InlineKeyboardButton(f"{'✅' if u['digest'] else '❌'} Утренний план дня", callback_data='set:digest'),
           types.InlineKeyboardButton(f"🌅 Время плана: {u['digest_hour']}:00", callback_data='set:dhour'))
    return "⚙️ <b>НАСТРОЙКИ</b>\n\nНажимай, чтобы переключить.", kb


# --- ДОСТУП ---
def allowed(uid):
    return not ALLOWED or str(uid) in ALLOWED


# --- НАПОМИНАНИЯ ---
def send_safe(chat_id, text, **kw):
    try:
        bot.send_message(chat_id, text, **kw)
        return True
    except Exception as e:
        print(f"send error to {chat_id}: {e}")
        return False


def reminder_tick():
    now = now_local()
    users = {r[0]: r for r in db("SELECT uid, chat_id, lead_min, digest, digest_hour, last_digest FROM users")}

    rows = db("SELECT id, uid, title, due, has_time, pre_sent, due_sent FROM tasks "
              "WHERE done=0 AND due IS NOT NULL AND (pre_sent=0 OR due_sent=0)")
    for tid, uid, title, due_s, has_time, pre_sent, due_sent in rows:
        u = users.get(uid)
        if not u:
            continue
        _, chat_id, lead, digest_on, _, _ = u
        due = datetime.strptime(due_s, FMT)

        if not has_time:
            # Задачи «на день» показываем в утреннем плане; если он выключен — шлём отдельно
            if not due_sent and now >= due:
                if not digest_on:
                    send_safe(chat_id, f"📅 Сегодня: <b>{esc(title)}</b>", reply_markup=task_actions_kb(tid))
                db("UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?", (tid,), commit=True)
            continue

        if not due_sent and now >= due:
            late = now - due > timedelta(minutes=10)
            prefix = '⚠️ Просрочено' if late else '🔔 Пора'
            send_safe(chat_id, f"{prefix}: <b>{esc(title)}</b>\n🗓 {fmt_due(due_s, 1)}",
                      reply_markup=task_actions_kb(tid))
            db("UPDATE tasks SET pre_sent=1, due_sent=1 WHERE id=?", (tid,), commit=True)
        elif not pre_sent and lead and now >= due - timedelta(minutes=lead):
            left = int((due - now).total_seconds() // 60)
            send_safe(chat_id, f"⏰ Через {fmt_lead(max(left, 1))}: <b>{esc(title)}</b>\n🗓 {fmt_due(due_s, 1)}",
                      reply_markup=task_actions_kb(tid))
            db("UPDATE tasks SET pre_sent=1 WHERE id=?", (tid,), commit=True)

    today_s = now.strftime('%Y-%m-%d')
    for uid, chat_id, _, digest_on, digest_hour, last_digest in users.values():
        if digest_on and now.hour >= digest_hour and last_digest != today_s:
            db("UPDATE users SET last_digest=? WHERE uid=?", (today_s, uid), commit=True)
            body, kb = build_list(uid, only_today=True)
            if kb:  # пустой план не шлём
                send_safe(chat_id, "☀️ Доброе утро!\n\n" + body, reply_markup=kb)


def reminder_loop():
    while True:
        try:
            reminder_tick()
        except Exception as e:
            print(f"reminder error: {e}")
        time.sleep(CHECK_EVERY_SEC)


# --- ХЕНДЛЕРЫ ---
def register_handlers():
    @bot.message_handler(commands=['start', 'help'])
    def start_cmd(m):
        if not allowed(m.from_user.id):
            return
        get_user(m.from_user.id, m.chat.id)
        set_mode(m.from_user.id)
        bot.send_message(m.chat.id, HELP, reply_markup=main_kb())

    @bot.message_handler(commands=['list'])
    def list_cmd(m):
        if not allowed(m.from_user.id):
            return
        body, kb = build_list(m.from_user.id)
        bot.send_message(m.chat.id, body, reply_markup=kb)

    @bot.message_handler(commands=['today'])
    def today_cmd(m):
        if not allowed(m.from_user.id):
            return
        body, kb = build_list(m.from_user.id, only_today=True)
        bot.send_message(m.chat.id, body, reply_markup=kb)

    @bot.message_handler(func=lambda m: m.text in MENU_BUTTONS)
    def menu_handler(m):
        uid = m.from_user.id
        if not allowed(uid):
            return
        get_user(uid, m.chat.id)
        set_mode(uid)
        if m.text == BTN_ALL:
            body, kb = build_list(uid)
            bot.send_message(m.chat.id, body, reply_markup=kb)
        elif m.text == BTN_TODAY:
            body, kb = build_list(uid, only_today=True)
            bot.send_message(m.chat.id, body, reply_markup=kb)
        elif m.text == BTN_DONE:
            rows = db("SELECT title, done_at FROM tasks WHERE uid=? AND done=1 ORDER BY done_at DESC LIMIT 15",
                      (str(uid),))
            if not rows:
                return bot.send_message(m.chat.id, "Пока ничего не выполнено. Всё впереди 💪")
            txt = "✅ <b>ВЫПОЛНЕНО</b>\n━━━━━━━━━━━━━━\n" + '\n'.join(
                f"<s>{esc(t)}</s> — <i>{d[8:10]}.{d[5:7]}</i>" for t, d in rows)
            kb = types.InlineKeyboardMarkup()
            kb.add(types.InlineKeyboardButton('🧹 Очистить выполненные', callback_data='clear_done'))
            bot.send_message(m.chat.id, txt, reply_markup=kb)
        elif m.text == BTN_SET:
            body, kb = settings_view(uid)
            bot.send_message(m.chat.id, body, reply_markup=kb)
        elif m.text == BTN_HELP:
            bot.send_message(m.chat.id, HELP, reply_markup=main_kb())

    @bot.message_handler(content_types=['text'])
    def text_handler(m):
        uid = m.from_user.id
        if not allowed(uid):
            return
        u = get_user(uid, m.chat.id)
        text = (m.text or '').strip()
        if not text:
            return

        # Режим смены срока
        if u['mode'].startswith('EDIT:'):
            tid = int(u['mode'].split(':')[1])
            set_mode(uid)
            p = parse_task(text, now_local())
            if text.lower() in ('без срока', 'нет', '-'):
                set_due(uid, tid, None, False)
            elif not p.due:
                return bot.send_message(m.chat.id, "🤔 Не понял срок. Попробуй: <code>завтра в 15:00</code>, "
                                                   "<code>в пятницу</code>, <code>через 2 часа</code>")
            else:
                set_due(uid, tid, p.due, p.has_time)
            t = get_task(uid, tid)
            if t:
                bot.send_message(m.chat.id, "✏️ Срок обновлён\n\n" + task_card_text(t),
                                 reply_markup=task_actions_kb(tid))
            return

        lines = [ln.strip(' -•*') for ln in text.split('\n') if ln.strip(' -•*')]
        created = []
        for line in lines[:20]:
            p = parse_task(line[:300], now_local())
            tid = add_task(uid, p.title[:200], p.due, p.has_time)
            created.append((tid, p))

        if len(created) == 1:
            tid, p = created[0]
            kb = types.InlineKeyboardMarkup(row_width=2)
            if p.due:
                txt = f"✅ Записал: <b>{esc(p.title)}</b>\n🗓 {fmt_due(p.due.strftime(FMT), p.has_time)}"
                if p.has_time and u['lead']:
                    txt += f"\n⏰ Напомню за {fmt_lead(u['lead'])} и в момент срока"
                elif not p.has_time:
                    txt += "\n☀️ Будет в утреннем плане на этот день"
                kb.add(types.InlineKeyboardButton('📅 Изменить срок', callback_data=f'edit:{tid}'),
                       types.InlineKeyboardButton('↩️ Отменить', callback_data=f'del:{tid}'))
            else:
                txt = f"✅ Записал: <b>{esc(p.title)}</b>\n📝 без срока — когда сделать?"
                kb.add(types.InlineKeyboardButton('🌆 Сегодня вечером', callback_data=f'eve:{tid}'),
                       types.InlineKeyboardButton('🌅 Завтра', callback_data=f'tmr:{tid}'),
                       types.InlineKeyboardButton('📅 Указать срок', callback_data=f'edit:{tid}'),
                       types.InlineKeyboardButton('↩️ Отменить', callback_data=f'del:{tid}'))
            bot.send_message(m.chat.id, txt, reply_markup=kb)
        else:
            txt = f"✅ Записал {len(created)} задач:\n" + '\n'.join(
                f"• {esc(p.title)}" + (f" — <i>{fmt_due(p.due.strftime(FMT), p.has_time)}</i>" if p.due else '')
                for _, p in created)
            kb = types.InlineKeyboardMarkup()
            kb.add(types.InlineKeyboardButton('📋 Открыть список', callback_data='list:all'))
            bot.send_message(m.chat.id, txt, reply_markup=kb)

    @bot.callback_query_handler(func=lambda c: True)
    def cb_handler(c):
        uid = c.from_user.id
        if not allowed(uid):
            return bot.answer_callback_query(c.id)
        chat_id, msg_id = c.message.chat.id, c.message.message_id
        action, _, arg = c.data.partition(':')

        def edit(text, kb=None):
            try:
                bot.edit_message_text(text, chat_id, msg_id, reply_markup=kb)
            except Exception:
                bot.send_message(chat_id, text, reply_markup=kb)

        if action == 'list':
            bot.answer_callback_query(c.id)
            body, kb = build_list(uid)
            return edit(body, kb)

        if action == 'set':
            u = get_user(uid)
            if arg == 'lead':
                i = LEAD_OPTIONS.index(u['lead']) if u['lead'] in LEAD_OPTIONS else 0
                db("UPDATE users SET lead_min=? WHERE uid=?",
                   (LEAD_OPTIONS[(i + 1) % len(LEAD_OPTIONS)], str(uid)), commit=True)
            elif arg == 'digest':
                db("UPDATE users SET digest=1-digest WHERE uid=?", (str(uid),), commit=True)
            elif arg == 'dhour':
                i = DIGEST_HOURS.index(u['digest_hour']) if u['digest_hour'] in DIGEST_HOURS else 0
                db("UPDATE users SET digest_hour=? WHERE uid=?",
                   (DIGEST_HOURS[(i + 1) % len(DIGEST_HOURS)], str(uid)), commit=True)
            bot.answer_callback_query(c.id, '✅')
            body, kb = settings_view(uid)
            return edit(body, kb)

        if action == 'clear_done':
            db("DELETE FROM tasks WHERE uid=? AND done=1", (str(uid),), commit=True)
            bot.answer_callback_query(c.id, '🧹 Очищено')
            return edit("🧹 Выполненные задачи удалены.")

        try:
            tid = int(arg)
        except ValueError:
            return bot.answer_callback_query(c.id)
        t = get_task(uid, tid)
        if not t:
            bot.answer_callback_query(c.id, 'Задача не найдена')
            return

        now = now_local()
        if action == 'card':
            bot.answer_callback_query(c.id)
            edit(task_card_text(t), task_actions_kb(tid, with_back=True))
        elif action == 'done':
            db("UPDATE tasks SET done=1, done_at=? WHERE id=?", (now.strftime(FMT), tid), commit=True)
            bot.answer_callback_query(c.id, '🔥 Красавчик!')
            left = db("SELECT COUNT(*) FROM tasks WHERE uid=? AND done=0", (str(uid),))[0][0]
            kb = types.InlineKeyboardMarkup()
            kb.add(types.InlineKeyboardButton(f'📋 Осталось: {left}', callback_data='list:all'))
            edit(f"✅ <s>{esc(t[1])}</s>\nСделано!", kb)
        elif action == 'del':
            db("DELETE FROM tasks WHERE id=?", (tid,), commit=True)
            bot.answer_callback_query(c.id, 'Удалено')
            edit(f"🗑 Удалено: <s>{esc(t[1])}</s>")
        elif action in ('snz', 'tmr', 'eve'):
            if action == 'snz':
                new_due, has_time, note = now + timedelta(hours=1), True, '⏰ Напомню через час'
            elif action == 'eve':
                new_due = now.replace(hour=19, minute=0)
                if new_due <= now:
                    new_due = now + timedelta(hours=1)
                has_time, note = True, '🌆 Перенёс на вечер'
            else:
                old = datetime.strptime(t[2], FMT) if t[2] else None
                keep_time = bool(old and t[3])
                new_due = datetime.combine(now.date() + timedelta(days=1),
                                           old.time() if keep_time else datetime.min.time().replace(hour=DEFAULT_HOUR))
                has_time, note = keep_time, '🌅 Перенёс на завтра'
            set_due(uid, tid, new_due, has_time)
            bot.answer_callback_query(c.id, note)
            edit(note + "\n\n" + task_card_text(get_task(uid, tid)), task_actions_kb(tid))
        elif action == 'edit':
            set_mode(uid, f'EDIT:{tid}')
            bot.answer_callback_query(c.id)
            bot.send_message(chat_id, f"📅 Когда сделать «{esc(t[1])}»?\n\nНапиши, например: "
                                      "<code>завтра в 15:00</code>, <code>в пятницу</code>, "
                                      "<code>через 2 часа</code> или <code>без срока</code>")
        else:
            bot.answer_callback_query(c.id)


if __name__ == '__main__':
    if not TOKEN:
        raise SystemExit("Укажи токен бота: export BOT_TOKEN=...")
    init_db()
    register_handlers()
    threading.Thread(target=reminder_loop, daemon=True).start()
    print("Бот запущен")
    bot.infinity_polling(skip_pending=True)
