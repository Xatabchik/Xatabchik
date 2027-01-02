"""Правила рассмотрения заявки. Ничего не перечисляют и не меняют в подписке."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

VERSION = "4.1–4.10/v1"
WINDOW = timedelta(hours=24)
MSK = timezone(timedelta(hours=3))
DECISIONS = {
    "request": "Запросить сведения",
    "review": "Передать на проверку",
    "deny": "Отказать с причиной",
    "approve": "Одобрить",
}
GROUNDS = {
    "4.2": "4.2 · Доступ не предоставлен",
    "4.3": "4.3 · Активированная подписка",
    "4.4": "4.4 · Проверка платежа",
    "4.5–4.6": "4.5–4.6 · Оплата посреднику",
    "4.8–4.10": "4.8–4.10 · Автопродление",
    "law": "Основание по закону",
}
SCALES = {
    "RUB": 2,
    "XTR": 0,
    "TON": 9,
    "USDT": 6,
    "USDC": 6,
    "BTC": 8,
    "ETH": 18,
    "LTC": 8,
    "TRX": 6,
    "BNB": 18,
    "USD": 2,
    "EUR": 2,
}


class RefundError(ValueError):
    """Сообщение без платёжных секретов, пригодное для показа администратору."""


def minor_units(value, currency: str) -> int:
    """Никогда не округлять ввод или подменять неизвестный актив рублями."""
    places = SCALES.get(currency)
    text = str(value).strip()
    if places is None or not re.fullmatch(r"[0-9]{1,18}(?:[.,][0-9]{1,18})?", text):
        raise RefundError("Проверьте сумму и исходную валюту платежа.")
    whole, _, fraction = text.replace(",", ".").partition(".")
    if fraction[places:].strip("0"):
        raise RefundError("Слишком много знаков после запятой для этой валюты.")
    amount = int(whole + fraction[:places].ljust(places, "0"))
    if not 0 < amount <= 2**63 - 1:
        raise RefundError("Сумма должна быть положительной и в пределах операции.")
    return amount


def money(amount: int, currency: str) -> str:
    return f"{Decimal(amount).scaleb(-SCALES[currency]):f} {currency}"


def instant(value) -> datetime | None:
    """SQLite CURRENT_TIMESTAMP — UTC. Не подставлять текущее время вместо пропуска."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, timezone.utc)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


def msk(value) -> str:
    dt = instant(value)
    return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M:%S МСК") if dt else "Не установлено"


def window(start, submitted, automatic: bool) -> dict:
    start, submitted = instant(start), instant(submitted)
    if automatic:
        return {"deadline": "Не применяется", "eligible": False, "label": "Автопродление"}
    if not start or not submitted:
        return {"deadline": "Не установлен", "eligible": None, "label": "Нужна проверка"}
    deadline = start + WINDOW
    return {
        "deadline": msk(deadline),
        "eligible": submitted <= deadline,
        "label": "В срок · не гарантия одобрения" if submitted <= deadline else "Срок истёк",
    }


def renewal_status(consent, charged, disabled) -> str:
    consent, charged, disabled = map(instant, (consent, charged, disabled))
    if not consent or not charged or not disabled or consent >= charged:
        return "Нужна проверка истории и согласия"
    if charged >= disabled:
        return "Нужна проверка списания при отключении или после него"
    return "Списание до отключения"


def validate_decision(case: dict, form: dict) -> dict:
    """Сохраняем именно проверенные факты, а не произвольный словарь из HTTP."""
    choice, ground = form.get("choice"), form.get("ground")
    reason = (form.get("reason") or "").strip()
    if choice not in DECISIONS or ground not in GROUNDS or not 1 <= len(reason) <= 2000:
        raise RefundError("Укажите решение, основание и мотивировку (до 2000 символов).")
    facts = {
        k: form.get(k) == "yes"
        for k in (
            "proof",
            "service_fault",
            "impossible",
            "legal_checked",
            "period_checked",
            "consent_disputed",
        )
    }
    facts["access"] = form.get("access", "unknown")
    if facts["access"] not in ("provided", "absent", "unknown", "disputed"):
        raise RefundError("Проверьте сведения о предоставлении доступа.")
    decision = dict(choice=choice, ground=ground, reason=reason, facts=facts, amount=None)
    if choice in ("request", "review"):
        return decision
    if not facts["legal_checked"]:
        raise RefundError("Проверьте права по закону и условия п. 4.2.")
    if choice == "deny" and ground == "4.5–4.6" and not facts["proof"]:
        if case["paid"] or form.get("intermediary") != "yes":
            raise RefundError("Отсутствие документа само по себе не подтверждает перепродажу.")
        facts["intermediary"] = True
        return decision
    if form.get("intermediary") == "yes" or (
        facts["access"] == "provided" and (facts["service_fault"] or facts["impossible"])
    ):
        raise RefundError("Противоречивые данные. Передайте обращение на проверку.")
    if not case["paid"] or not case["document"] or not facts["proof"]:
        raise RefundError("Подтвердите поступление и документ о прямом платеже сервису.")
    mandatory = (
        case["subscription"]
        and facts["access"] == "absent"
        and facts["service_fault"]
        and facts["impossible"]
    )
    if mandatory and (choice != "approve" or ground != "4.2"):
        raise RefundError("Подтверждён п. 4.2: положен полный возврат с учётом возвращённого.")
    if case.get("awaiting_delivery") and not mandatory and ground != "law":
        raise RefundError("Выдача не подтверждена. Проверьте п. 4.2 и возможность исполнения.")
    if choice == "deny":
        if not case["subscription"] or facts["access"] != "provided":
            raise RefundError("Предоставление доступа не подтверждено. Передайте на проверку.")
        if case["automatic"]:
            if (
                case["renewal_status"] != "Списание до отключения"
                or facts["consent_disputed"]
                or ground != "4.8–4.10"
            ):
                raise RefundError("Спорное списание требует проверки истории и согласия.")
        elif ground != "4.3":
            raise RefundError("Проверьте основание отказа.")
        return decision
    if case["blocked"]:
        raise RefundError(case["blocked"])
    if not facts["period_checked"]:
        raise RefundError("Согласуйте последствия для оплаченного периода, чека и начислений.")
    amount = minor_units(form.get("amount"), case["currency"])
    if amount > case["available"]:
        raise RefundError("Сумма превышает доступный остаток.")
    if ground == "4.2":
        if not mandatory or amount != case["available"]:
            raise RefundError("Пункт 4.2 требует подтверждения всех условий и полной суммы остатка.")
    elif ground == "4.3":
        if (
            not case["subscription"]
            or case["automatic"]
            or facts["access"] != "provided"
            or case["window"]["eligible"] is not True
            or case["disputed"]
        ):
            raise RefundError("Исключение по п. 4.3 неприменимо. Проверьте п. 4.2 и права по закону.")
    elif ground != "law":
        raise RefundError("Для одобрения укажите п. 4.2, исключение по п. 4.3 или основание по закону.")
    decision["amount"] = amount
    return decision
