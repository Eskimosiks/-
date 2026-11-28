"""
Личный ассистент продуктивности в Telegram.

- Принимает сообщения свободным текстом и сам решает: записать задачу,
  поставить напоминание, отметить выполненное, запомнить факт о тебе.
- Напоминает в заданное время (кнопки: готово / +1 час / завтра).
- Утренний бриф и вечерний итог по расписанию.
- Предлагает следующие шаги по твоим текущим задачам и целям (/ideas).

Мозг — Claude API (tool use). Данные — локальный SQLite.
Бот отвечает только владельцу (OWNER_ID), остальных игнорирует.
"""

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import telebot
from anthropic import beta_tool
from dotenv import load_dotenv
from telebot import types
from telebot.apihelper import ApiTelegramException

# --- CONFIG ---
BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Warsaw"))
MODEL = os.getenv("MODEL", "claude-opus-5-5")
DB_FILE = os.getenv("DB_FILE", str(BASE / "assistant.db"))
MORNING_TIME = os.getenv("MORNING_TIME", "08:30")
EVENING_TIME = os.getenv("EVENING_TIME", "21:00")
DIGEST_WINDOW_H = 3  # если бот был выключен, бриф шлётся не позже чем через 3 часа

# $ за 1M токенов: (input, output, cache read). Для оценки расходов в /cost.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}

DT_FMT = "%Y-%m-%d %H:%M"
D_FMT = "%Y-%m-%d"
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("assistant")

bot = telebot.TeleBot(BOT_TOKEN, parse_mode=None)
client = anthropic.Anthropic(max_retries=3)
agent_lock = threading.Lock()


# --- БАЗА ---
def db(sql, params=()):
    with sqlite3.connect(DB_FILE, timeout=20) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql, params)
        rows = cur.fetchall()
        conn.commit()
        return rows


def db_insert(sql, params=()):
    with sqlite3.connect(DB_FILE, timeout=20) as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def init_db():
    db("PRAGMA journal_mode=WAL;")
    db("""CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        notes TEXT DEFAULT '',
        project TEXT DEFAULT '',
        priority INTEGER DEFAULT 2,
        due TEXT DEFAULT '',
        remind_at TEXT DEFAULT '',
        reminded INTEGER DEFAULT 0,
        recur TEXT DEFAULT '',
        status TEXT DEFAULT 'open',
        created_at TEXT,
        done_at TEXT DEFAULT '')""")
    db("""CREATE TABLE IF NOT EXISTS facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, created_at TEXT)""")
    db("""CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, text TEXT, ts TEXT)""")
    db("""CREATE TABLE IF NOT EXISTS usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, model TEXT,
        input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER, cost REAL)""")
    db("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")


def now():
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def now_str():
    return now().strftime(DT_FMT)


def meta_get(key):
    r = db("SELECT value FROM meta WHERE key=?", (key,))
    return r[0]["value"] if r else None


def meta_set(key, value):
    db("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# --- ПРОВЕРКА ДАТ ---
def parse_dt(value, field):
    """Принимает 'YYYY-MM-DD HH:MM' или 'YYYY-MM-DD'. Возвращает нормализованную строку."""
    value = (value or "").strip()
    if not value:
        return ""
    for fmt in (DT_FMT, D_FMT):
        try:
            return datetime.strptime(value, fmt).strftime(fmt)
        except ValueError:
            continue
    raise ValueError(f"{field}: неверный формат '{value}', нужно YYYY-MM-DD HH:MM или YYYY-MM-DD")


def parse_remind(value):
    value = parse_dt(value, "remind_at")
    if value and len(value) == 10:  # только дата -> утро
        value += " 09:00"
    return value


def task_line(t):
    parts = [f"#{t['id']}", f"[P{t['priority']}]", t["title"]]
    if t["project"]:
        parts.append(f"| проект: {t['project']}")
    if t["due"]:
        parts.append(f"| срок: {t['due']}")
    if t["remind_at"] and not t["reminded"]:
        parts.append(f"| напомнить: {t['remind_at']}")
    if t["recur"]:
        parts.append(f"| повтор: {t['recur']}")
    if t["notes"]:
        parts.append(f"| заметка: {t['notes']}")
    return " ".join(parts)


def get_task(task_id):
    r = db("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not r:
        raise ValueError(f"Задача #{task_id} не найдена")
    return r[0]


def shift_recur(dt_str, recur):
    if not dt_str:
        return ""
    fmt = DT_FMT if len(dt_str) > 10 else D_FMT
    step = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1)}.get(recur)
    if not step:
        return dt_str
    dt = datetime.strptime(dt_str, fmt) + step
    while dt < now():  # если бот долго был выключен — догоняем
        dt += step
    return dt.strftime(fmt)


# --- ИНСТРУМЕНТЫ ДЛЯ CLAUDE ---
@beta_tool
def add_task(title: str, due: str = "", remind_at: str = "", project: str = "",
             priority: int = 2, notes: str = "", recur: str = "") -> str:
    """Создать задачу или напоминание.

    Args:
        title: Коротко и конкретно, с глагола: «Позвонить в ZUS», «Оплатить аренду».
        due: Срок, 'YYYY-MM-DD HH:MM' или 'YYYY-MM-DD'. Пусто, если срока нет.
        remind_at: Когда прислать напоминание, 'YYYY-MM-DD HH:MM'. Пусто — без напоминания.
        project: Направление/проект (например «бизнес», «учёба», «здоровье»). Пусто, если неясно.
        priority: 1 — важно и срочно, 2 — обычно, 3 — когда-нибудь.
        notes: Детали, если пользователь их дал.
        recur: '' — разово, 'daily' — каждый день, 'weekly' — каждую неделю.
    """
    if recur not in ("", "daily", "weekly"):
        raise ValueError("recur: допустимо '', 'daily', 'weekly'")
    if priority not in (1, 2, 3):
        raise ValueError("priority: допустимо 1, 2, 3")
    due = parse_dt(due, "due")
    remind_at = parse_remind(remind_at)
    if recur and not remind_at:
        raise ValueError("Для повторяющейся задачи нужен remind_at")
    warn = ""
    if remind_at and remind_at < now_str():
        warn = " (внимание: время напоминания уже прошло — оно придёт сразу)"
    task_id = db_insert(
        "INSERT INTO tasks (title, due, remind_at, project, priority, notes, recur, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (title.strip(), due, remind_at, project.strip(), priority, notes.strip(), recur, now_str()))
    return f"Создана задача #{task_id}{warn}"


@beta_tool
def update_task(task_id: int, title: str | None = None, due: str | None = None,
                remind_at: str | None = None, project: str | None = None,
                priority: int | None = None, notes: str | None = None) -> str:
    """Изменить поля существующей задачи. Передавай только то, что меняется. Пустая строка очищает поле.

    Args:
        task_id: Номер задачи.
        title: Новое название.
        due: Новый срок 'YYYY-MM-DD HH:MM' или 'YYYY-MM-DD'.
        remind_at: Новое время напоминания 'YYYY-MM-DD HH:MM'.
        project: Новый проект.
        priority: 1, 2 или 3.
        notes: Новые заметки.
    """
    get_task(task_id)
    fields = {}
    if title is not None:
        fields["title"] = title.strip()
    if due is not None:
        fields["due"] = parse_dt(due, "due")
    if remind_at is not None:
        fields["remind_at"] = parse_remind(remind_at)
        fields["reminded"] = 0
    if project is not None:
        fields["project"] = project.strip()
    if priority is not None:
        if priority not in (1, 2, 3):
            raise ValueError("priority: допустимо 1, 2, 3")
        fields["priority"] = priority
    if notes is not None:
        fields["notes"] = notes.strip()
    if not fields:
        return "Нечего менять"
    sets = ", ".join(f"{k}=?" for k in fields)
    db(f"UPDATE tasks SET {sets} WHERE id=?", (*fields.values(), task_id))
    return f"Задача #{task_id} обновлена"


def _complete(task_id):
    t = get_task(task_id)
    if t["status"] != "open":
        return f"Задача #{task_id} уже закрыта"
    if t["recur"]:
        # если напоминание уже сработало, оно само переехало на следующий раз — не сдвигаем повторно
        today = now().strftime(D_FMT)
        remind = shift_recur(t["remind_at"], t["recur"]) if t["remind_at"][:10] <= today else t["remind_at"]
        due = shift_recur(t["due"], t["recur"]) if t["due"] and t["due"][:10] <= today else t["due"]
        db("UPDATE tasks SET remind_at=?, due=?, reminded=0, done_at=? WHERE id=?",
           (remind, due, now_str(), task_id))
        return f"#{task_id} отмечена на сегодня (повторяющаяся, остаётся в списке)"
    db("UPDATE tasks SET status='done', done_at=? WHERE id=?", (now_str(), task_id))
    return f"Задача #{task_id} выполнена"


@beta_tool
def complete_task(task_id: int) -> str:
    """Отметить задачу выполненной.

    Args:
        task_id: Номер задачи.
    """
    return _complete(task_id)


@beta_tool
def drop_task(task_id: int) -> str:
    """Убрать задачу без выполнения (неактуальна, передумал, дубль).

    Args:
        task_id: Номер задачи.
    """
    get_task(task_id)
    db("UPDATE tasks SET status='dropped', done_at=? WHERE id=?", (now_str(), task_id))
    return f"Задача #{task_id} убрана"


@beta_tool
def list_closed_tasks(days: int = 7) -> str:
    """Показать выполненные и убранные задачи за последние N дней (открытые и так есть в контексте).

    Args:
        days: За сколько дней, 1–90.
    """
    days = max(1, min(int(days), 90))
    since = (now() - timedelta(days=days)).strftime(DT_FMT)
    rows = db("SELECT * FROM tasks WHERE status!='open' AND done_at>=? ORDER BY done_at DESC LIMIT 50", (since,))
    if not rows:
        return "Нет закрытых задач за этот период"
    return "\n".join(f"{task_line(t)} | {t['status']} {t['done_at']}" for t in rows)


@beta_tool
def remember_fact(text: str) -> str:
    """Запомнить устойчивый факт о пользователе: цель, проект, ограничение, график, предпочтение.
    Не для разовых мелочей и не для задач.

    Args:
        text: Факт одной фразой, например «Цель на 2027 — запустить интернет-магазин».
    """
    fact_id = db_insert("INSERT INTO facts (text, created_at) VALUES (?, ?)", (text.strip(), now_str()))
    return f"Запомнил факт ({fact_id})"


@beta_tool
def forget_fact(fact_id: int) -> str:
    """Удалить устаревший или неверный факт.

    Args:
        fact_id: Номер факта.
    """
    db("DELETE FROM facts WHERE id=?", (fact_id,))
    return f"Факт ({fact_id}) удалён"


TOOLS = [add_task, update_task, complete_task, drop_task, list_closed_tasks, remember_fact, forget_fact]


# --- ПРОМПТ И КОНТЕКСТ ---
PROFILE = (BASE / "profile.md").read_text(encoding="utf-8") if (BASE / "profile.md").exists() else ""

SYSTEM = f"""Ты — личный ассистент по продуктивности пользователя в Telegram. Твоя задача — чтобы дела доводились до конца.

Как работать с сообщениями:
- Пользователь пишет свободно. Сам решай, что делать, и сразу используй инструменты, не переспрашивая.
- Дело, задача, «надо», «не забыть» → add_task. Даты вида «завтра», «в пятницу», «через 2 часа» считай от текущего времени из контекста.
- «Напомни» без времени → поставь разумное время сам (через час, если речь о сегодня; иначе завтра 09:00) и скажи, какое.
- «Сделал», «готово», «закрыл» → complete_task по подходящей задаче. Если подходящих несколько — выбери самую вероятную и назови её.
- Устойчивые сведения о пользователе (цели, проекты, ограничения, график, предпочтения) → remember_fact. Мелочи не записывай, дубли не создавай.
- Одно сообщение может содержать несколько дел — запиши все.
- Не выдумывай задач, которых пользователь не называл.

Идеи и советы:
- Предлагай только следующие конкретные шаги по уже существующим задачам и целям: максимум 3, у каждого — оценка времени.
- Не предлагай новые проекты, пока есть незавершённые. Новое — только если список задач пуст.
- Если видишь распыление (много открытых проектов, новые идеи вместо завершения старых, задачи висят неделями) — скажи прямо, одной фразой, и предложи, что закрыть или выкинуть.

Стиль ответа:
- По-русски, коротко, без вступлений и воодушевления. После действия — одна-две строки, например: «✅ Записал: Позвонить в ZUS — напомню завтра в 10:00».
- Форматирование Telegram: можно *жирный* и списки с «•». Без заголовков #, без таблиц.

Профиль пользователя:
{PROFILE}
"""


def build_context(extra=""):
    n = now()
    today = n.strftime(D_FMT)
    tasks = db("SELECT * FROM tasks WHERE status='open' ORDER BY priority, COALESCE(NULLIF(due,''),'9999'), id")
    done_today = db("SELECT * FROM tasks WHERE done_at LIKE ? AND (status='done' OR recur!='')", (today + "%",))
    facts = db("SELECT * FROM facts ORDER BY id")
    hist = list(reversed(db("SELECT role, text FROM history ORDER BY id DESC LIMIT 10")))

    parts = [f"Сейчас: {n.strftime(DT_FMT)}, {WEEKDAYS[n.weekday()]}."]
    parts.append("<open_tasks>\n" + ("\n".join(task_line(t) for t in tasks) or "нет") + "\n</open_tasks>")
    parts.append("<done_today>\n" + ("\n".join(f"#{t['id']} {t['title']}" for t in done_today) or "нет") + "\n</done_today>")
    parts.append("<facts>\n" + ("\n".join(f"({f['id']}) {f['text']}" for f in facts) or "нет") + "\n</facts>")
    if hist:
        parts.append("<recent_chat>\n" + "\n".join(f"{h['role']}: {h['text']}" for h in hist) + "\n</recent_chat>")
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


def log_usage(u, kind):
    if u is None:
        return
    inp = u.input_tokens or 0
    out = u.output_tokens or 0
    cr = getattr(u, "cache_read_input_tokens", 0) or 0
    cw = getattr(u, "cache_creation_input_tokens", 0) or 0
    p_in, p_out, p_cr = PRICES.get(MODEL, PRICES["claude-opus-5-5"])
    cost = (inp * p_in + cw * p_in * 1.25 + cr * p_cr + out * p_out) / 1_000_000
    db("INSERT INTO usage (ts, kind, model, input, output, cache_read, cache_write, cost) VALUES (?,?,?,?,?,?,?,?)",
       (now_str(), kind, MODEL, inp, out, cr, cw, cost))


def run_agent(prompt, kind="chat", effort="low"):
    """Один запуск агента: контекст + запрос -> ответ. Инструменты исполняются автоматически."""
    with agent_lock:
        try:
            runner = client.beta.messages.tool_runner(
                model=MODEL,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                thinking={"type": "adaptive"},
                output_config={"effort": effort},
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS,
                max_iterations=8,
                messages=[{"role": "user", "content": build_context(prompt)}],
            )
            last = None
            for message in runner:
                log_usage(message.usage, kind)
                last = message
        except anthropic.AuthenticationError:
            return "⚠️ Claude API: неверный ANTHROPIC_API_KEY."
        except anthropic.PermissionDeniedError:
            return "⚠️ Claude API: у ключа нет доступа к модели."
        except anthropic.RateLimitError:
            return "⚠️ Claude API: лимит запросов, попробуй через минуту."
        except anthropic.BadRequestError as e:
            log.error("Bad request: %s", e.message)
            return "⚠️ Claude API отклонил запрос (подробности в логах). Если закончились кредиты — пополни баланс в Console."
        except anthropic.APIStatusError as e:
            log.error("API error %s: %s", e.status_code, e.message)
            return f"⚠️ Claude API: ошибка {e.status_code}, попробуй позже."
        except anthropic.APIConnectionError:
            return "⚠️ Нет связи с Claude API. Команды /tasks и /today работают и без него."

    if last is None:
        return "⚠️ Пустой ответ."
    if last.stop_reason == "refusal":
        return "Не могу помочь с этим запросом."
    reply = "".join(b.text for b in last.content if b.type == "text").strip()
    return reply or "✅"


def save_history(role, text):
    db("INSERT INTO history (role, text, ts) VALUES (?, ?, ?)", (role, text[:600], now_str()))
    db("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 100)")


# --- TELEGRAM ---
def send(chat_id, text, **kw):
    for i in range(0, len(text), 4000):
        chunk = text[i:i + 4000]
        try:
            bot.send_message(chat_id, chunk, parse_mode="Markdown", **kw)
        except ApiTelegramException:
            bot.send_message(chat_id, chunk, **kw)  # кривая разметка — шлём как есть


def is_owner(m):
    return m.from_user and m.from_user.id == OWNER_ID


def reminder_kb(task_id):
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(types.InlineKeyboardButton("✅ Готово", callback_data=f"done_{task_id}"),
           types.InlineKeyboardButton("⏰ +1 час", callback_data=f"snooze_{task_id}"),
           types.InlineKeyboardButton("📅 Завтра", callback_data=f"tmrw_{task_id}"))
    return kb


def tasks_text(only_today=False):
    rows = db("SELECT * FROM tasks WHERE status='open' ORDER BY priority, COALESCE(NULLIF(due,''),'9999'), id")
    if only_today:
        today = now().strftime(D_FMT)
        rows = [t for t in rows if (t["due"] and t["due"][:10] <= today) or
                (t["remind_at"] and t["remind_at"][:10] <= today and not t["reminded"])]
    if not rows:
        return "На сегодня пусто." if only_today else "Открытых задач нет."
    lines = []
    for t in rows:
        mark = "🔴" if t["priority"] == 1 else "⚪️" if t["priority"] == 2 else "💤"
        overdue = " ⚠️просрочено" if t["due"] and t["due"] < now().strftime(DT_FMT if len(t["due"]) > 10 else D_FMT) else ""
        when = f" — {t['due']}" if t["due"] else ""
        if t["recur"]:
            when += f" 🔁 {t['remind_at'][11:]}"
        lines.append(f"{mark} #{t['id']} {t['title']}{when}{overdue}")
    return ("📅 Сегодня:\n" if only_today else "📋 Задачи:\n") + "\n".join(lines)


HELP = """🧠 Личный ассистент

Пиши как человеку:
• `завтра в 10 позвонить в ZUS`
• `напомни в пятницу оплатить аренду`
• `каждый день в 22:00 — план на завтра`
• `сделал ZUS`
• `моя цель — к лету выйти на 3000 zł в месяц с проекта`

Команды:
/today — что на сегодня
/tasks — все открытые задачи
/ideas — следующие шаги по твоим целям
/brief — бриф прямо сейчас
/facts — что я о тебе знаю
/cost — расходы на API за месяц"""


@bot.message_handler(commands=["start", "help"], func=is_owner)
def cmd_start(m):
    send(m.chat.id, HELP)


@bot.message_handler(commands=["tasks"], func=is_owner)
def cmd_tasks(m):
    send(m.chat.id, tasks_text())


@bot.message_handler(commands=["today"], func=is_owner)
def cmd_today(m):
    send(m.chat.id, tasks_text(only_today=True))


@bot.message_handler(commands=["facts"], func=is_owner)
def cmd_facts(m):
    rows = db("SELECT * FROM facts ORDER BY id")
    text = "\n".join(f"({f['id']}) {f['text']}" for f in rows) if rows else "Пока ничего. Расскажи о целях и проектах."
    send(m.chat.id, "🧠 Что я знаю:\n" + text + "\n\nУдалить: напиши «забудь факт N».")


@bot.message_handler(commands=["cost"], func=is_owner)
def cmd_cost(m):
    month = now().strftime("%Y-%m")
    r = db("SELECT COUNT(*) c, COALESCE(SUM(cost),0) s FROM usage WHERE ts LIKE ?", (month + "%",))[0]
    t = db("SELECT COALESCE(SUM(cost),0) s FROM usage WHERE ts LIKE ?", (now().strftime(D_FMT) + "%",))[0]
    days = now().day
    send(m.chat.id, f"💸 Claude API ({MODEL})\nСегодня: ${t['s']:.3f}\nЗа месяц: ${r['s']:.2f} ({r['c']} запросов)\n"
                    f"Прогноз на месяц: ~${r['s'] / days * 30:.2f}")


@bot.message_handler(commands=["ideas"], func=is_owner)
def cmd_ideas(m):
    bot.send_chat_action(m.chat.id, "typing")
    reply = run_agent("Запрос: предложи до 3 следующих конкретных шагов по моим текущим задачам и целям, "
                      "с оценкой времени. Если я распыляюсь — скажи прямо.", kind="ideas", effort="medium")
    send(m.chat.id, reply)


@bot.message_handler(commands=["brief"], func=is_owner)
def cmd_brief(m):
    bot.send_chat_action(m.chat.id, "typing")
    send(m.chat.id, run_agent(MORNING_PROMPT, kind="brief", effort="medium"))


@bot.message_handler(content_types=["voice", "audio", "video_note"], func=is_owner)
def on_voice(m):
    send(m.chat.id, "Голосовые пока не понимаю — напиши текстом.")


@bot.message_handler(content_types=["text"], func=is_owner)
def on_text(m):
    bot.send_chat_action(m.chat.id, "typing")
    reply = run_agent("Новое сообщение пользователя:\n" + m.text)
    save_history("user", m.text)
    save_history("assistant", reply)
    send(m.chat.id, reply)


@bot.callback_query_handler(func=lambda c: c.from_user.id == OWNER_ID)
def on_callback(c):
    bot.answer_callback_query(c.id)
    action, _, raw_id = c.data.partition("_")
    try:
        task_id = int(raw_id)
        t = get_task(task_id)
    except ValueError:
        return
    if action == "done":
        result = "✅ " + _complete(task_id)
    elif action == "snooze":
        new = (now() + timedelta(hours=1)).strftime(DT_FMT)
        db("UPDATE tasks SET remind_at=?, reminded=0 WHERE id=?", (new, task_id))
        result = f"⏰ Напомню в {new[11:]}"
    elif action == "tmrw":
        new = (now() + timedelta(days=1)).strftime(D_FMT) + " 09:00"
        db("UPDATE tasks SET remind_at=?, reminded=0 WHERE id=?", (new, task_id))
        result = "📅 Напомню завтра в 09:00"
    else:
        return
    try:
        bot.edit_message_text(f"⏰ {t['title']}\n{result}", c.message.chat.id, c.message.message_id)
    except ApiTelegramException:
        send(c.message.chat.id, result)


# --- ПЛАНИРОВЩИК ---
MORNING_PROMPT = ("Запрос: утренний бриф. Коротко: 1) просроченное и на сегодня; 2) один главный фокус дня; "
                  "3) до 3 конкретных шагов по текущим целям с оценкой времени. Если задач нет — спроси, что в планах.")
EVENING_PROMPT = ("Запрос: вечерний итог. Коротко: 1) что закрыто сегодня; 2) что осталось и что перенести на завтра; "
                  "3) задачи, которые висят больше 7 дней, — предложи сделать, разбить или выкинуть. "
                  "Закончи одним вопросом: что главное на завтра?")


def check_reminders():
    due = db("SELECT * FROM tasks WHERE status='open' AND reminded=0 AND remind_at!='' AND remind_at<=?", (now_str(),))
    for t in due:
        text = f"⏰ {t['title']}" + (f"\n{t['notes']}" if t["notes"] else "")
        try:
            bot.send_message(OWNER_ID, text, reply_markup=reminder_kb(t["id"]))
        except ApiTelegramException as e:
            log.error("Reminder send failed: %s", e)
            continue
        if t["recur"]:
            db("UPDATE tasks SET remind_at=? WHERE id=?", (shift_recur(t["remind_at"], t["recur"]), t["id"]))
        else:
            db("UPDATE tasks SET reminded=1 WHERE id=?", (t["id"],))


def check_digest(key, at_time, prompt):
    n = now()
    today = n.strftime(D_FMT)
    start = datetime.strptime(f"{today} {at_time}", DT_FMT)
    if not (start <= n < start + timedelta(hours=DIGEST_WINDOW_H)) or meta_get(key) == today:
        return
    meta_set(key, today)  # ставим сразу, чтобы не слать дважды при ошибке
    send(OWNER_ID, run_agent(prompt, kind=key, effort="medium"))


def scheduler():
    while True:
        try:
            check_reminders()
            check_digest("morning", MORNING_TIME, MORNING_PROMPT)
            check_digest("evening", EVENING_TIME, EVENING_PROMPT)
        except Exception:
            log.exception("Scheduler error")
        time.sleep(30)


if __name__ == "__main__":
    init_db()
    threading.Thread(target=scheduler, daemon=True).start()
    log.info("Assistant started, model=%s, tz=%s", MODEL, TZ)
    bot.infinity_polling(skip_pending=True)
