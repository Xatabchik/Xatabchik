import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from shop_bot import contests
from shop_bot.bot import phone_ui

MSK = timezone(timedelta(hours=3))
WIN_RULE = (
    "Билет выигрывает только один раз. Разные билеты одного человека "
    "могут получить несколько призов в одном конкурсе."
)
PAGE_SIZE = 10
WINS_PAGE_SIZE = 5
_FRAME = re.compile(
    r"(detail|list|archive|tickets|all|wins|results|help|ticket):([0-9]{1,19}):([0-9]{1,9})"
)


def _when(timestamp):
    return datetime.fromtimestamp(timestamp, MSK).strftime("%d.%m.%Y в %H:%M МСК")


def _button(text, target):
    return InlineKeyboardButton(text=text, callback_data=target)


def _route(view, item_id=0, page=0, back=""):
    """Keep recent screens in the message itself, within Telegram's 64-byte limit."""
    target = f"contest:{view}:{item_id}:{page}"
    if back:
        for frame in back.removeprefix("contest:").split("|"):
            if len(target) + len(frame) + 1 > 64:
                break
            target += "|" + frame
    return target


def _parse_route(data):
    # Older messages do not identify a contest. Resolve them against today's default.
    if data in {"contest", "contest:help"}:
        return ("detail" if data == "contest" else "help"), None, 0, ""
    old = re.fullmatch(r"contest:(tickets|results):([0-9]{1,9})", data)
    if old:
        return old[1], None, int(old[2]), ""
    frames = data.removeprefix("contest:").split("|")
    for frame in frames:
        match = _FRAME.fullmatch(frame)
        if not match or int(match[2]) >= 2**63:
            return None
    view, item, page = frames[0].split(":")
    back = "contest:" + "|".join(frames[1:]) if len(frames) > 1 else ""
    return view, int(item) or None, int(page), back


async def contest_screen_for(
    user_id, view="detail", requested_page=0, *, contest_id=None, ticket_id=None, back=""
):
    view = view or "detail"
    source = {"all": "tickets", "wins": "wins", "ticket": "ticket"}.get(view, "contest")
    state = await asyncio.to_thread(
        contests.participant_state,
        user_id,
        contest_id,
        view=source,
        ticket_id=ticket_id,
        page=requested_page if view in {"tickets", "all", "wins"} else 0,
        size=WINS_PAGE_SIZE if view == "wins" else PAGE_SIZE,
    )
    if not state or (view == "ticket" and not state["tickets"]):
        return _hidden_screen()
    contact = None
    if view == "ticket":
        win = state["tickets"][0]["win"]
        if (
            win
            and win["issued_at"] is None
            and await asyncio.to_thread(phone_ui.phone_request_enabled)
        ):
            contact = bool(await asyncio.to_thread(phone_ui.current_phone, user_id))
    return _screen(state, view, requested_page, back, contact)


def _phase(contest, now):
    if contest["drawn_at"] is not None:
        return "🏁 Конкурс завершён."
    if not contest["enabled"]:
        return "⏸ Конкурс приостановлен."
    if now < contest["starts_at"]:
        return f"🗓 Старт: {_when(contest['starts_at'])}"
    if now >= contest["ends_at"]:
        return "Приём завершён. Ждём итогов эфира."
    return "Билеты принимаются"


def _slice(items, requested, size=PAGE_SIZE):
    pages = max(1, (len(items) + size - 1) // size)
    page = max(0, min(requested, pages - 1))
    return items[page * size : (page + 1) * size], page, pages


def _text_page(lines, requested, limit=2500):
    """Leave room for the fixed text of the message. Escape after splitting."""
    chunks = [""]
    for line in lines:
        if len(chunks[-1]) + len(line) + 1 > limit and chunks[-1]:
            chunks.append("")
        while len(line) > limit:
            chunks[-1] = line[:limit]
            chunks.append("")
            line = line[limit:]
        chunks[-1] += ("\n" if chunks[-1] else "") + line
    page = max(0, min(requested, len(chunks) - 1))
    return escape(chunks[page]), page, len(chunks)


def _ticket_status(ticket, cid, status):
    win = ticket["win"]
    if win and win["contest_id"] == cid:
        return f"Выиграл · {win['place']} место"
    return escape(status)


def _win_lines(win):
    return [
        "",
        f"<b>{win['place']} место · {escape(win['prize'])}</b>",
        escape(win["title"]),
        f"<code>#{win['label']}</code> · "
        + ("Приз выдан" if win["issued_at"] is not None else "Ожидает выдачи"),
    ]


def _screen(state, view, requested_page, back, contact):
    contest = state["contest"]
    cid = contest["id"]
    title = escape(contest["title"])
    drawn = contest["drawn_at"] is not None
    now = int(time.time())
    rows = []
    item_id = cid if view in {"detail", "help", "tickets", "results"} else 0
    page, pages = 0, 1
    ticket_keys = []

    def target(name, ident=0):
        return _route(name, ident, back=_route(view, item_id, page, back))

    if view in {"list", "archive"}:
        archived = view == "archive"
        lines = ["<b>🏆 Завершённые</b>" if archived else "<b>🎟 Все конкурсы</b>"]
        items, page, pages = _slice(
            [c for c in state["contests"] if (c["drawn_at"] is not None) == archived],
            requested_page,
        )
        for item in items:
            lines += [
                "",
                f"<b>{escape(item['title'])}</b>",
                f"{_phase(item, now)} · {_when(item['draw_at'])}",
                f"Ваши билеты: <b>{item['count']}</b>",
            ]
            rows.append([_button(item["title"], target("detail", item["id"]))])
        if not items:
            lines += [
                "",
                "Завершённых конкурсов пока нет." if archived else "Нет текущих конкурсов.",
            ]
    elif view in {"tickets", "all"}:
        lines = ["<b>🎟 Мои билеты</b>", ""]
        if view == "tickets":
            lines.append(title)
        lines += [f"Всего билетов: <b>{state['count']}</b>", ""]
        page, pages = state["page"], state["pages"]
        for ticket in state["tickets"]:
            status = _ticket_status(ticket, item_id, ticket["status"])
            lines.append(f"<code>#{ticket['label']}</code> · {status}")
            ticket_keys.append((ticket["label"], ticket["id"]))
        if not ticket_keys:
            lines.append("Билетов пока нет.")
            if view == "tickets" and contest["description"]:
                lines += ["", escape(contest["description"])]
        if view == "all":
            lines += ["", "Один номер может участвовать в нескольких конкурсах."]
    elif view in {"results", "wins"}:
        if view == "results":
            lines = ["<b>🏆 Итоги конкурса</b>", title]
            wins, page, pages = _slice(
                state["wins"] if drawn else [], requested_page, WINS_PAGE_SIZE
            )
            if not drawn:
                lines += ["", "Итоги будут опубликованы после эфира."]
            elif not wins:
                lines += ["", "У вас нет выигрышей в этом конкурсе."]
        else:
            lines = ["<b>🏆 Мои выигрыши</b>"]
            wins, page, pages = state["wins"], state["page"], state["pages"]
            if not wins:
                lines += ["", "Выигрышей пока нет."]
        for win in wins:
            lines += _win_lines(win)
            ticket_keys.append((win["label"], win["ticket_id"]))
    elif view == "ticket":
        ticket = state["tickets"][0]
        item_id = ticket["id"]
        lines = [
            f"<b>🎟 Билет #{ticket['label']}</b>",
            "",
            f"{escape(ticket['reason'])} · {_when(ticket['awarded_at'])}",
        ]
        if ticket["win"]:
            lines += _win_lines(ticket["win"])
            if contact is False:
                rows.append([_button("Получить приз", f"contest:phone:{item_id}")])
            elif contact is True:
                lines.append("Контакт указан.")
        items, page, pages = _slice(ticket["contests"], requested_page)
        lines += ["", "<b>Участие в конкурсах</b>"]
        for item in items:
            status = _ticket_status(ticket, item["id"], item["status"])
            lines.append(f"{escape(item['title'])} · {status}")
            rows.append([_button(item["title"], target("detail", item["id"]))])
        lines += ["", WIN_RULE]
    elif view == "help":
        lines = ["<b>🎟 Как получать билеты?</b>", ""]
        rules, page, pages = _text_page(
            ("• " + rule for rule in contest["rule_lines"]), requested_page
        )
        if rules:
            lines.append(rules)
        for field in ("description", "help_text"):
            if contest[field]:
                lines += ["", escape(contest[field])]
        lines += [
            "",
            "Билеты начисляются один раз и участвуют во всех подходящих конкурсах.",
            "",
            WIN_RULE,
        ]
        rows.append([_button("Мои билеты", _route("tickets", cid, back=back))])
    else:
        lines = [f"<b>🎟 {title}</b>", ""]
        if drawn or not contest["enabled"] or not contest["starts_at"] <= now < contest["ends_at"]:
            lines.append(_phase(contest, now))
        if not drawn:
            lines += [
                f"⏳ <b>Билеты до:</b> {_when(contest['ends_at'])}",
                f"🏆 <b>Розыгрыш:</b> {_when(contest['draw_at'])}",
            ]
        if contest["description"]:
            lines += ["", "<b>Условия конкурса</b>", escape(contest["description"])]
        if contest["prizes"]:
            prizes, page, pages = _text_page(contest["prizes"].splitlines(), requested_page)
            lines += ["", "<b>Призы</b>", prizes]
        lines += ["", f"Ваши билеты: <b>{contest['count']}</b>"]
        if drawn:
            rows.append([_button("Итоги розыгрыша", _route("results", cid, back=back))])
        rows += [
            [_button("Как получать билеты?", _route("help", cid, back=back))],
            [_button("Мои билеты", _route("tickets", cid, back=back))],
            [_button("Все конкурсы", target("list"))],
            [_button("Мои выигрыши", target("wins"))],
        ]
    keys = [_button(f"#{label}", target("ticket", ident)) for label, ident in ticket_keys]
    rows.extend(keys[i : i + 2] for i in range(0, len(keys), 2))
    if pages > 1:
        rows.append(
            [
                _button("‹", _route(view, item_id, max(0, page - 1), back)),
                _button(f"{page + 1} / {pages}", "contest:noop"),
                _button("›", _route(view, item_id, min(pages - 1, page + 1), back)),
            ]
        )
    if view in {"tickets", "list"}:
        rows.append([_button("Все мои билеты", target("all"))])
    if view == "list":
        rows += [
            [_button("Мои выигрыши", target("wins"))],
            [_button("Завершённые", target("archive"))],
        ]
    if view in {"tickets", "results", "help"}:
        rows.append([_button("О конкурсе", _route("detail", cid, back=back))])
    elif back or view != "detail":
        rows.append([_button("Назад", back or "contest")])
    rows.append([_button("☰ В меню", "back_to_main_menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _hidden_screen():
    return (
        "<b>🎟 Конкурсы</b>\n\nСейчас конкурсов нет.",
        InlineKeyboardMarkup(inline_keyboard=[[_button("☰ В меню", "back_to_main_menu")]]),
    )


def register_contest(router):
    @router.callback_query(
        F.message.chat.type == "private",
        F.data.regexp(r"^contest(?::|$)"),
    )
    async def open_contest(callback, state):
        await callback.answer()
        if callback.data == "contest:noop" or not isinstance(callback.message, Message):
            return
        route = _parse_route(callback.data)
        if not route:
            return
        view, ident, requested, back = route
        await phone_ui.leave_contest_phone(callback.message, state, callback.from_user.id)
        text, keyboard = await contest_screen_for(
            callback.from_user.id,
            view,
            requested,
            contest_id=ident if view != "ticket" else None,
            ticket_id=ident if view == "ticket" else None,
            back=back,
        )
        try:
            await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    @router.message(Command("contest"), F.chat.type == "private")
    async def contest_command(message, state):
        await phone_ui.leave_contest_phone(message, state, message.from_user.id)
        text, keyboard = await contest_screen_for(message.from_user.id)
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
