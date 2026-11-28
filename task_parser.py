"""Разбор задачи на русском: вытаскивает срок из текста и оставляет чистое название.

Понимает:
  сегодня / завтра / послезавтра
  в понедельник, во вторник, в пт ...
  25.12, 25.12.2026, 25 декабря
  в 18:00, в 18.30, к 9, в 7 вечера, в 9 утра
  утром / днём / в обед / вечером / ночью
  через 20 минут / через час / через полчаса / через 3 дня / через неделю
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, date, time
from typing import Optional

DEFAULT_HOUR = 9  # если указан день без времени — напоминаем в это время

WEEKDAYS = {
    'понедельник': 0, 'пн': 0,
    'вторник': 1, 'вт': 1,
    'среду': 2, 'среда': 2, 'ср': 2,
    'четверг': 3, 'чт': 3,
    'пятницу': 4, 'пятница': 4, 'пт': 4,
    'субботу': 5, 'суббота': 5, 'сб': 5,
    'воскресенье': 6, 'вс': 6,
}

MONTHS = {
    'январ': 1, 'феврал': 2, 'март': 3, 'апрел': 4, 'ма': 5, 'июн': 6,
    'июл': 7, 'август': 8, 'сентябр': 9, 'октябр': 10, 'ноябр': 11, 'декабр': 12,
}

PARTS_OF_DAY = {
    'утром': 9, 'с утра': 9, 'днем': 13, 'днём': 13, 'в обед': 13,
    'вечером': 19, 'ночью': 23,
}

RE_RELATIVE = re.compile(
    r'\bчерез\s+(?:(полчаса)|(\d+)?\s*(минут[уы]?|мин|час(?:а|ов)?|ч|дн(?:я|ей)|день|недел[юиь]|нед))\b')
RE_DAYWORD = re.compile(r'\b(?:на\s+)?(послезавтра|сегодня|завтра)\b')
RE_WEEKDAY_FULL = re.compile(
    r'\b(?:в|во|на)?\s*(понедельник|вторник|среду|среда|четверг|пятницу|пятница|субботу|суббота|воскресенье)\b')
RE_WEEKDAY_SHORT = re.compile(r'\b(?:в|во)\s+(пн|вт|ср|чт|пт|сб|вс)\b')
RE_DATE_NUM = re.compile(r'\b(?:на\s+|к\s+|до\s+)?(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b(?!\s*(?:утра|вечера|дня|ночи))')
RE_DATE_WORD = re.compile(
    r'\b(?:на\s+|к\s+|до\s+)?(\d{1,2})\s+(январ[яь]|феврал[яь]|марта?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|августа?|'
    r'сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])\b')
RE_TIME_COLON = re.compile(r'\b(?:в|к|на|до)?\s*([01]?\d|2[0-3]):([0-5]\d)\b')
RE_TIME_SUFFIX = re.compile(r'\b(?:в|к|на|до)?\s*(\d{1,2})(?:[.:]([0-5]\d))?\s*(утра|вечера|дня|ночи)\b')
RE_TIME_HOUR = re.compile(r'\b(?:в|к|до)\s+(\d{1,2})(?:\s*(?:час(?:а|ов)?|ч))?\b(?![.:,]?\d)')
RE_TIME_DOT = re.compile(r'\b(?:в|к|до)\s+([01]?\d|2[0-3])\.([0-5]\d)\b')
RE_PART_OF_DAY = re.compile(r'\b(с утра|утром|днем|днём|в обед|вечером|ночью)\b')
RE_LEADING_FILLER = re.compile(r'^\s*(?:напомни(?:ть)?(?:\s+мне)?|мне\s+)?\s*(?:надо|нужно|не\s+забыть)?\s*', re.I)
RE_DANGLING = re.compile(r'(?:^|\s)(?:в|во|на|к|до|и|,)\s*$', re.I)


@dataclass
class ParsedTask:
    title: str
    due: Optional[datetime]      # локальное время (naive)
    has_time: bool               # было ли указано конкретное время


class _Masker:
    """Хранит текст, из которого вырезаются уже распознанные куски."""

    def __init__(self, text: str):
        self.original = text
        self.low = text.lower()
        self.spans = []

    def find(self, regex):
        for m in regex.finditer(self.low):
            if not any(m.start() < e and s < m.end() for s, e in self.spans):
                return m
        return None

    def take(self, m):
        self.spans.append((m.start(), m.end()))

    def adjacent_to_taken(self, m, gap=3):
        return any(abs(m.start() - e) <= gap or abs(s - m.end()) <= gap for s, e in self.spans)

    def remainder(self) -> str:
        chars = list(self.original)
        for s, e in self.spans:
            for i in range(s, e):
                chars[i] = ' '
        return ''.join(chars)


def _clean_title(text: str) -> str:
    t = re.sub(r'\s+', ' ', text).strip(' ,.;-—')
    t = RE_LEADING_FILLER.sub('', t)
    for _ in range(3):
        t = RE_DANGLING.sub('', t).strip(' ,.;-—')
    t = re.sub(r'^(?:в|во|на|к|до)\s+', '', t, flags=re.I) if len(t.split()) > 1 else t
    t = re.sub(r'\s+', ' ', t).strip(' ,.;-—')
    return (t[:1].upper() + t[1:]) if t else ''


def parse_task(text: str, now: Optional[datetime] = None) -> ParsedTask:
    now = now or datetime.now()
    mk = _Masker(text)

    # 1. Относительное время: "через 2 часа" — сразу готовый срок
    m = mk.find(RE_RELATIVE)
    if m:
        mk.take(m)
        if m.group(1):
            delta = timedelta(minutes=30)
        else:
            n = int(m.group(2) or 1)
            unit = m.group(3)
            if unit.startswith('мин'):
                delta = timedelta(minutes=n)
            elif unit.startswith('ч'):
                delta = timedelta(hours=n)
            elif unit.startswith('д'):
                delta = timedelta(days=n)
            else:
                delta = timedelta(weeks=n)
        due = (now + delta).replace(second=0, microsecond=0)
        has_time = delta < timedelta(days=1)
        # "через 3 дня в 15:00" — уточняем время
        t = _find_time(mk, force=True)
        if t:
            due = datetime.combine(due.date(), t)
            has_time = True
        title = _clean_title(mk.remainder()) or text.strip()
        if not has_time:
            due = due.replace(hour=DEFAULT_HOUR, minute=0)
        return ParsedTask(title, due, has_time)

    # 2. День
    day: Optional[date] = None
    explicit_weekday = None
    m = mk.find(RE_DAYWORD)
    if m:
        mk.take(m)
        day = now.date() + timedelta(days={'сегодня': 0, 'завтра': 1, 'послезавтра': 2}[m.group(1)])
    if day is None:
        m = mk.find(RE_WEEKDAY_FULL) or mk.find(RE_WEEKDAY_SHORT)
        if m:
            mk.take(m)
            explicit_weekday = WEEKDAYS[m.group(1)]
            ahead = (explicit_weekday - now.weekday()) % 7
            day = now.date() + timedelta(days=ahead)
    if day is None:
        m = mk.find(RE_DATE_WORD)
        if m:
            d = int(m.group(1))
            mon = next(v for k, v in MONTHS.items() if m.group(2).startswith(k))
            day = _safe_date(now, d, mon, None)
            if day:
                mk.take(m)
    if day is None:
        m = mk.find(RE_DATE_NUM)
        if m and int(m.group(2)) <= 12:
            day = _safe_date(now, int(m.group(1)), int(m.group(2)), m.group(3))
            if day:
                mk.take(m)

    # 3. Время
    t = _find_time(mk, force=day is not None)

    if day is None and t is None:
        return ParsedTask(_clean_title(text) or text.strip(), None, False)

    if day is None:
        due = datetime.combine(now.date(), t)
        if due <= now:
            due += timedelta(days=1)
        return ParsedTask(_clean_title(mk.remainder()) or text.strip(), due, True)

    has_time = t is not None
    due = datetime.combine(day, t or time(DEFAULT_HOUR, 0))
    # "в пятницу в 10" сказанное в пятницу в 12 — значит следующая пятница
    if explicit_weekday is not None and has_time and due <= now:
        due += timedelta(days=7)
    return ParsedTask(_clean_title(mk.remainder()) or text.strip(), due, has_time)


def _find_time(mk: _Masker, force: bool) -> Optional[time]:
    m = mk.find(RE_TIME_COLON)
    if m:
        mk.take(m)
        return time(int(m.group(1)), int(m.group(2)))
    m = mk.find(RE_TIME_SUFFIX)
    if m:
        h, mi, suf = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if suf in ('вечера', 'дня') and h < 12:
            h += 12
        if suf == 'ночи' and h == 12:
            h = 0
        if 0 <= h <= 23:
            mk.take(m)
            return time(h, mi)
    m = mk.find(RE_TIME_DOT)
    if m and (force or mk.adjacent_to_taken(m)):
        mk.take(m)
        return time(int(m.group(1)), int(m.group(2)))
    m = mk.find(RE_TIME_HOUR)
    if m and int(m.group(1)) <= 23:
        tail = mk.low[m.end():].lstrip()
        looks_like_time = (mk.adjacent_to_taken(m) or not tail or tail[0] in ',.!?;'
                           or re.match(r'час|ч\b', tail))
        if looks_like_time:
            mk.take(m)
            return time(int(m.group(1)), 0)
    m = mk.find(RE_PART_OF_DAY)
    if m:
        mk.take(m)
        return time(PARTS_OF_DAY[m.group(1)], 0)
    return None


def _safe_date(now: datetime, d: int, mon: int, year: Optional[str]) -> Optional[date]:
    try:
        if year:
            y = int(year)
            if y < 100:
                y += 2000
            return date(y, mon, d)
        res = date(now.year, mon, d)
        if res < now.date():
            res = date(now.year + 1, mon, d)
        return res
    except ValueError:
        return None
