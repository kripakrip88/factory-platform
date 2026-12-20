# -*- coding: utf-8 -*-
"""Рабочие дни для срока изготовления (шаг З-15) — чистые функции, без ORM.

«15 раб. дней с момента оплаты»: день оплаты не считается, отсчёт — со
следующего дня (как ст. 191 ГК РФ: срок начинается на следующий день после
события). Пятница + 1 рабочий день = понедельник.

Какие дни рабочие и какие праздники — решает вызывающий (project_task.py:
календарь рабочего времени компании, его «Общие выходные»). Здесь только
счёт.
"""
import datetime
import re

WEEKDAYS = frozenset(range(5))  # пн–пт
# Предохранитель: календарь без единого рабочего дня или праздники сплошняком
# не должны вешать сохранение. Дальше этого — «не посчитали».
MAX_SPAN_DAYS = 3660

_LEAD_DAYS_RE = re.compile(
    r"(?:(\d{1,3})\s*[-–—]\s*)?(\d{1,3})\s*"
    r"(?:раб(?:оч(?:их|ие|его|им))?\.?\s*д(?:н(?:ей|я|и)?\.?|\.)|"
    r"р\.?\s*/?\s*д\.?|"
    r"календ(?:арн(?:ых|ые))?\.?\s*д(?:н(?:ей|я|и)|\.?)|"
    r"к\.?\s*/?\s*д\.?|"
    r"дн(?:ей|я|и|\.)?)(?![а-яёa-z])",
    re.IGNORECASE,
)
_DRAWINGS_RE = re.compile(r"черт[её]ж|согласован", re.IGNORECASE)
_INVOICE_DATE_RE = re.compile(r"дат[аые]\s+сч[её]т|с\s+момента\s+выставлен", re.IGNORECASE)


def add_work_days(start, days, workdays=WEEKDAYS, holidays=frozenset()):
    """Дата, когда истекают days рабочих дней от start.

    start сам не считается. days <= 0 — вернёт start. Нет ни
    одного рабочего дня недели — пн–пт. Не уложились в 10 лет — None.
    """
    if not start:
        return None
    if days <= 0:
        return start
    workdays = frozenset(workdays) or WEEKDAYS
    holidays = frozenset(holidays or ())
    current = start
    left = days
    for _step in range(MAX_SPAN_DAYS):
        current += datetime.timedelta(days=1)
        if current.weekday() in workdays and current not in holidays:
            left -= 1
            if not left:
                return current
    return None


def count_work_days(start, end, workdays=WEEKDAYS, holidays=frozenset()):
    """Количество рабочих дней от start (не включая) до end (включая).

    Если end < start — возвращает отрицательное число рабочих дней.
    """
    if not start or not end or start == end:
        return 0
    workdays = frozenset(workdays) or WEEKDAYS
    holidays = frozenset(holidays or ())
    sign = 1 if end > start else -1
    lo, hi = (start, end) if end > start else (end, start)
    span = min((hi - lo).days, MAX_SPAN_DAYS)
    count = 0
    current = lo
    for _step in range(span):
        current += datetime.timedelta(days=1)
        if current.weekday() in workdays and current not in holidays:
            count += 1
    return sign * count


def parse_lead_info(text):
    """Извлечь (days, lead_from) из текста условий/примечания счёта.

    Примеры:
      «10 рабочих дней» -> (10, 'payment')
      «5-7 р.д.» -> (7, 'payment')
      «14 календарных дней с даты счёта» -> (14, 'invoice')
      «15 раб. дней после согласования чертежей» -> (15, 'drawings')
    Если число дней не найдено — (0, None).
    """
    if not text:
        return 0, None
    m = _LEAD_DAYS_RE.search(text)
    if not m:
        return 0, None
    days = int(m.group(2))
    if days <= 0:
        return 0, None
    if _DRAWINGS_RE.search(text):
        lead_from = "drawings"
    elif _INVOICE_DATE_RE.search(text):
        lead_from = "invoice"
    else:
        lead_from = "payment"
    return days, lead_from
