import asyncio
import json
import logging
from dataclasses import asdict
from html import escape
from time import time
from weakref import WeakValueDictionary

from aiogram import Bot, Router, F, types
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest

from shop_bot import smart_support
from shop_bot.data_manager.remnawave_repository import (
    get_setting,
    add_support_message,
    get_user_tickets,
    get_ticket,
    get_ticket_messages,
    set_ticket_status,
    get_ticket_by_thread,
    update_ticket_subject,
    delete_ticket,
    is_admin,
    get_user,
    ban_user,
    unban_user,
)
from shop_bot.support_bot.ticket_media import save_ticket_media
from . import forum
from .draft import Draft, FIELDS, FILES
from .draft_media import read_attachment, validate_attachment
from .draft_view import screen
from .ticket_view import actions, button, can_request_refund, keyboard, menu, ticket_history, ticket_list

logger = logging.getLogger(__name__)

class SupportDialog(StatesGroup):
    waiting_for_subject = State()
    waiting_for_message = State()
    waiting_for_reply = State()


class AdminDialog(StatesGroup):
    waiting_for_note = State()


def get_support_router() -> Router:
    router = Router()

    # Диспетчер обрабатывает апдейты параллельно. Два файла альбома и
    # повторный клик должны видеть уже обновлённое состояние одного диалога.
    locks = WeakValueDictionary()

    @router.message.outer_middleware()
    @router.callback_query.outer_middleware()
    async def serialize_dialog(handler, event, data):
        message = event.message if isinstance(event, types.CallbackQuery) else event
        if not message or message.chat.type != "private":
            return await handler(event, data)
        async with locks.setdefault(event.from_user.id, asyncio.Lock()):
            state = data["state"]
            data["raw_state"] = await state.get_state()
            if _is_user_banned(event.from_user.id):
                await state.clear()
                if isinstance(event, types.CallbackQuery):
                    await event.answer()
                await message.answer(
                    "🚫 Ваш аккаунт заблокирован. Вы не можете писать в поддержку через этого бота.",
                    reply_markup=_support_contact_markup(),
                )
                return
            return await handler(event, data)

    def _is_user_banned(user_id: int) -> bool:
        if not user_id:
            return False
        try:
            user = get_user(int(user_id)) or {}
        except Exception:
            logger.exception("Не удалось проверить блокировку пользователя")
            return True
        return bool(user.get('is_banned'))

    def _get_latest_open_ticket(user_id: int) -> dict | None:
        try:
            tickets = get_user_tickets(user_id) or []
            open_tickets = [t for t in tickets if t.get('status') == 'open' and t.get("user_id") == user_id]
            if not open_tickets:
                return None
            return max(open_tickets, key=lambda t: int(t['ticket_id']))
        except Exception:
            return None

    def _admin_actions_kb(ticket_id: int) -> types.InlineKeyboardMarkup:
        try:
            t = get_ticket(ticket_id)
            status = (t and t.get('status')) or 'open'
        except Exception:
            status = 'open'
        try:
            user_id = int((t or {}).get('user_id')) if t else None
        except Exception:
            user_id = None
        is_banned = None
        if user_id:
            try:
                user_info = get_user(user_id) or {}
                is_banned = bool(user_info.get('is_banned'))
            except Exception:
                is_banned = None
        first_row: list[types.InlineKeyboardButton] = []
        if status == 'open':
            first_row.append(types.InlineKeyboardButton(text="✅ Закрыть", callback_data=f"admin_close_{ticket_id}"))
        else:
            first_row.append(types.InlineKeyboardButton(text="🔓 Переоткрыть", callback_data=f"admin_reopen_{ticket_id}"))
        inline_kb = [
            first_row,
            [types.InlineKeyboardButton(text="🗑 Удалить", callback_data=f"admin_delete_{ticket_id}")],
            [
                types.InlineKeyboardButton(text="⭐ Важно", callback_data=f"admin_star_{ticket_id}"),
                types.InlineKeyboardButton(text="👤 Пользователь", callback_data=f"admin_user_{ticket_id}"),
                types.InlineKeyboardButton(text="📝 Заметка", callback_data=f"admin_note_{ticket_id}"),
            ],
            [types.InlineKeyboardButton(text="🗒 Заметки", callback_data=f"admin_notes_{ticket_id}")],
        ]
        if user_id:
            if is_banned:
                inline_kb.append([
                    types.InlineKeyboardButton(text="✅ Разбанить", callback_data=f"admin_unban_user_{ticket_id}")
                ])
            else:
                inline_kb.append([
                    types.InlineKeyboardButton(text="🚫 Забанить", callback_data=f"admin_ban_user_{ticket_id}")
                ])
        return types.InlineKeyboardMarkup(inline_keyboard=inline_kb)

    async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
        if is_admin(user_id):
            return True
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            return member.status in [ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR]
        except Exception:
            return False

    async def _admin_ticket(callback: types.CallbackQuery, bot: Bot):
        message = callback.message
        thread_id = getattr(message, "message_thread_id", None)
        if not thread_id or message.chat.type != "supergroup":
            return None
        try:
            tid = int(callback.data.rsplit("_", 1)[1])
        except (IndexError, ValueError):
            return None
        if not 0 < tid < 2**63:
            return None
        ticket = get_ticket(tid)
        if (not ticket or str(ticket.get("forum_chat_id")) != str(message.chat.id)
                or ticket.get("message_thread_id") != thread_id):
            return None
        if not await _is_admin(bot, message.chat.id, callback.from_user.id):
            return None
        return ticket

    async def _show_draft(send, state, draft, error=None):
        text, markup = screen(draft)
        await state.set_data({"draft": asdict(draft)})
        await state.set_state(SupportDialog.waiting_for_message)
        if error:
            text = f"⚠️ {escape(str(error))}\n\n{text}"
        await send(text, reply_markup=markup)

    async def _begin(send, state, user_id, *, idea=False, payments_only=False):
        await state.clear()
        existing = _get_latest_open_ticket(user_id)
        if existing:
            tid = existing["ticket_id"]
            await send(
                f"У вас уже есть открытый тикет #{tid}. Продолжите переписку или закройте его перед созданием нового.",
                reply_markup=keyboard(button("Открыть переписку", f"support_view_{tid}"), *actions(existing)),
            )
            return
        draft = Draft(user_id, payments_only=payments_only)
        if idea:
            draft.choose_category("idea")
        await _show_draft(send, state, draft)

    async def _load(state, uid):
        raw = (await state.get_data()).get("draft")
        if not raw or raw["user_id"] != uid:
            return None
        if raw["expires"] <= time():
            await state.clear()
            return None
        return Draft(**raw)

    @router.message(CommandStart(), F.chat.type == "private")
    async def start_handler(message: types.Message, state: FSMContext):
        arg = (message.text or "").partition(" ")[2].strip()
        if arg in ("new", "idea", "paysupport"):
            await _begin(message.answer, state, message.from_user.id,
                         idea=arg == "idea", payments_only=arg == "paysupport")
            return
        await state.clear()
        await message.answer(
            get_setting("support_text") or "Раздел поддержки. Вы можете создать обращение или открыть существующее.",
            reply_markup=menu(),
        )

    @router.message(Command("paysupport"), F.chat.type == "private")
    async def payment_support(message: types.Message, state: FSMContext):
        await _begin(message.answer, state, message.from_user.id, payments_only=True)

    @router.message(Command("cancel"), F.chat.type == "private")
    async def cancel(message: types.Message, state: FSMContext):
        await state.clear()
        await message.answer("Отменено.", reply_markup=menu())

    @router.message(F.text.in_({"▶️ Начать", "✍️ Новое обращение", "💡 Предложить идею"}), F.chat.type == "private")
    async def new_ticket_text_button(message: types.Message, state: FSMContext):
        await _begin(message.answer, state, message.from_user.id, idea=message.text == "💡 Предложить идею")

    @router.callback_query(F.data == "support_new_ticket", F.message.chat.type == "private")
    async def support_new_ticket_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        await _begin(callback.message.edit_text, state, callback.from_user.id)

    @router.message(F.text == "📨 Мои обращения", F.chat.type == "private")
    async def my_tickets_text_button(message: types.Message, state: FSMContext):
        await state.clear()
        text, markup = ticket_list(get_user_tickets(message.from_user.id))
        await message.answer(text, reply_markup=markup)

    def _owned(uid, tid, *, opened=False):
        ticket = get_ticket(tid) if tid and 0 < tid < 2**63 else None
        if not ticket or ticket["user_id"] != uid or (opened and ticket["status"] != "open"):
            return None
        return ticket

    @router.callback_query(F.data.regexp(r"^support_refund_\d{1,19}$"), F.message.chat.type == "private")
    async def request_refund(callback: types.CallbackQuery, state: FSMContext):
        uid, tid = callback.from_user.id, int(callback.data.rsplit("_", 1)[1])
        ticket = _owned(uid, tid, opened=True)
        if not ticket or not can_request_refund(ticket):
            await callback.answer("Запрос возврата недоступен для этого обращения.", show_alert=True)
            return
        await callback.answer()
        draft = Draft(
            uid, existing_ticket_id=tid, existing_payment_id=ticket.get("payment_id"),
            receipt_on_file=smart_support.reusable_receipt(uid, tid),
            data={"category": "refund"}, step="payments",
        )
        if ticket.get("payment_id"):
            try:
                payment = json.loads(ticket.get("payment_snapshot") or "{}")
            except ValueError:
                payment = {}
            if isinstance(payment, dict) and payment.get("payment_id") == ticket["payment_id"]:
                draft.choose_payment(payment)
                draft.history.clear()
        await _show_draft(callback.message.edit_text, state, draft)

    async def _submit(bot, message, user, state, draft):
        if draft.existing_ticket_id:
            ticket = _owned(user.id, draft.existing_ticket_id, opened=True)
            if not ticket or not can_request_refund(ticket):
                await state.clear()
                await message.answer("Запрос возврата недоступен для этого обращения.", reply_markup=menu())
                return
            if draft.reuse_receipt and not smart_support.reusable_receipt(user.id, draft.existing_ticket_id):
                draft.receipt_on_file = False
                draft.go("receipt")
                await _show_draft(message.answer, state, draft, "Чек в обращении больше недоступен.")
                return
        try:
            files = {
                kind: await read_attachment(bot, file_id, image_only=kind != "receipt" or draft.image_only)
                for kind, file_id in draft.files.items()
            }
            kwargs = {"existing_ticket_id": draft.existing_ticket_id} if draft.existing_ticket_id else {}
            tid = await asyncio.to_thread(smart_support.submit, user.id, draft.data, files, **kwargs)
        except ValueError as exc:
            if not draft.existing_ticket_id and _get_latest_open_ticket(user.id):
                await _begin(message.answer, state, user.id)
            else:
                await _show_draft(message.answer, state, draft, exc)
            return
        except Exception:
            logger.exception("Ошибка регистрации обращения")
            await _show_draft(message.answer, state, draft, "Не удалось отправить обращение. Попробуйте ещё раз.")
            return
        await state.clear()
        ticket = _owned(user.id, tid)
        if not ticket:
            await message.answer(f"Обращение #{tid} сохранено.", reply_markup=menu())
            return
        text = (f"Обращение зарегистрировано. Проверим оплату и условия возврата, затем сообщим решение. Тикет #{tid}."
                if draft.category == "refund" else f"✅ Обращение создано: #{tid}. Мы ответим вам как можно скорее.")
        try:
            await message.answer(text, reply_markup=menu())
            text, markup = ticket_history(ticket, get_ticket_messages(tid))
            await message.answer(text, reply_markup=markup)
        finally:
            await forum.notify(bot, ticket, user, _admin_actions_kb, draft=draft, files=files)

    @router.callback_query(F.data.startswith("draft:"), F.message.chat.type == "private")
    async def draft_button(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
        draft = await _load(state, callback.from_user.id)
        if not draft or callback.data not in draft.buttons:
            await callback.answer("Кнопка устарела. Используйте последнее сообщение или начните заново.", show_alert=True)
            return
        await callback.answer()
        action, value = draft.buttons[callback.data]
        if action in ("cancel", "wait"):
            await state.clear()
            await callback.message.edit_text("Обращение не отправлено. При необходимости напишите нам снова.")
        elif action == "submit":
            await _submit(bot, callback.message, callback.from_user, state, draft)
        else:
            try:
                draft.choose(action, value)
                await _show_draft(callback.message.edit_text, state, draft)
            except ValueError as exc:
                await callback.message.answer(escape(str(exc)))

    async def _save_ticket_media(bot, message, ticket_id=None, *, image_only=False):
        if ticket_id is None:
            return await validate_attachment(bot, message, image_only=image_only)
        return await save_ticket_media(bot, message, ticket_id)

    @router.message(StateFilter(SupportDialog.waiting_for_subject, SupportDialog.waiting_for_message), F.chat.type == "private")
    async def support_message_received(message: types.Message, state: FSMContext, bot: Bot):
        draft = await _load(state, message.from_user.id)
        if not draft:
            await _begin(message.answer, state, message.from_user.id)
            return
        text = (message.text or "").strip()
        try:
            if draft.step in FILES:
                _media = await _save_ticket_media(bot, message, image_only=draft.step != "receipt" or draft.image_only)
                draft.use_file(draft.step, media=_media, caption=(message.caption or "").strip())
            elif draft.step == "custom":
                draft.set_field(draft.history[-1][0], text)
            elif draft.step in FIELDS:
                if not text or len(text) > 100 or text.startswith("/"):
                    raise ValueError("Выберите вариант или напишите часть названия до 100 символов.")
                draft.search, draft.offset = " ".join(text.split()), 0
            elif draft.step in ("idea", "review"):
                if not text or len(text) > 3500 or text.startswith("/"):
                    raise ValueError("Пришлите непустое текстовое сообщение до 3500 символов.")
                draft.data["text"] = text
                if draft.step == "idea":
                    await _submit(bot, message, message.from_user, state, draft)
                    return
            else:
                raise ValueError("Выберите вариант кнопкой.")
        except ValueError as exc:
            await _show_draft(message.answer, state, draft, exc)
            return
        await _show_draft(message.answer, state, draft)

    @router.callback_query(F.data.regexp(r"^support_(my_tickets|list_\d{1,8})$"), F.message.chat.type == "private")
    async def support_my_tickets_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        await state.clear()
        page = 0 if callback.data == "support_my_tickets" else int(callback.data.split("_")[-1])
        text, markup = ticket_list(get_user_tickets(callback.from_user.id), page)
        await callback.message.edit_text(text, reply_markup=markup)

    @router.callback_query(F.data.regexp(r"^support_view_\d{1,19}(_\d{1,8})?$"), F.message.chat.type == "private")
    async def support_view_ticket_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        parts = callback.data.split("_")
        ticket_id = int(parts[2])
        ticket = _owned(callback.from_user.id, ticket_id)
        if not ticket:
            await callback.message.edit_text("Тикет не найден или доступ запрещён.")
            return
        await state.clear()
        page = int(parts[3]) if len(parts) == 4 else None
        text, markup = ticket_history(ticket, get_ticket_messages(ticket_id), page)
        await callback.message.edit_text(text, reply_markup=markup)

    @router.callback_query(F.data.regexp(r"^support_reply_\d{1,19}$"), F.message.chat.type == "private")
    async def support_reply_prompt_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        ticket_id = int(callback.data.split("_")[-1])
        if not _owned(callback.from_user.id, ticket_id, opened=True):
            await callback.message.edit_text("Нельзя ответить на этот тикет.")
            return
        await state.set_data({"reply_ticket_id": ticket_id})
        await callback.message.edit_text("Напишите ваш ответ одним сообщением.",
                                         reply_markup=keyboard(button("Отмена", f"support_view_{ticket_id}")))
        await state.set_state(SupportDialog.waiting_for_reply)

    @router.message(SupportDialog.waiting_for_reply, F.chat.type == "private")
    async def support_reply_received(message: types.Message, state: FSMContext, bot: Bot):
        data = await state.get_data()
        ticket_id = data.get('reply_ticket_id')
        if not _owned(message.from_user.id, ticket_id, opened=True):
            await message.answer("Нельзя ответить на этот тикет.")
            await state.clear()
            return
        _media = await _save_ticket_media(bot, message, ticket_id)
        await _reply(bot, message, state, ticket_id, media=_media, explicit=True)

    async def _reply(bot, message, state, ticket_id, *, media, explicit=False):
        content = message.text or message.caption or ""
        if not content.strip() and not media:
            await message.answer("Пришлите текст или файл JPG, PNG или PDF до 10 МБ.")
            return
        # За время загрузки файла тикет мог быть закрыт в другом канале.
        ticket = _owned(message.from_user.id, ticket_id, opened=True)
        if not ticket or not add_support_message(ticket_id, sender="user", content=content, media=media):
            await state.clear()
            await message.answer("Не удалось отправить сообщение. Проверьте, что тикет открыт.")
            return
        await state.clear()
        text = "Сообщение отправлено." if explicit else f"✉️ Сообщение добавлено в ваш открытый тикет #{ticket_id}."
        if not media and (message.photo or message.document):
            text += " Не удалось сохранить вложение."
        try:
            await message.answer(text, reply_markup=keyboard(*actions(ticket)))
        finally:
            await forum.notify(bot, ticket, message.from_user, _admin_actions_kb, message=message, media=media)

    @router.message(F.is_topic_message == True)
    async def forum_thread_message_handler(message: types.Message, bot: Bot, state: FSMContext):
        try:
            if not message.message_thread_id:
                return
            forum_chat_id = message.chat.id
            thread_id = message.message_thread_id
            ticket = get_ticket_by_thread(str(forum_chat_id), int(thread_id))
            if not ticket:
                return
            if not message.from_user or message.from_user.id == bot.id:
                return
            if not await _is_admin(bot, forum_chat_id, message.from_user.id):
                return
            if await state.get_state() == AdminDialog.waiting_for_note.state:
                if (await state.get_data()).get("note_ticket_id") != ticket["ticket_id"]:
                    await message.answer("Заметка не сохранена. Вернитесь в тему выбранного тикета.")
                    return
                await admin_note_receive(message, state)
                return
            if ticket["status"] != "open":
                await message.answer("Тикет закрыт. Чтобы ответить, сначала переоткройте его.")
                return
            user_id = int(ticket["user_id"])
            content = (message.text or message.caption or "").strip()
            _media = await _save_ticket_media(bot, message, int(ticket['ticket_id']))
            if not _media and (message.photo or message.document):
                await message.answer("Ответ не отправлен. Прикрепите JPG, PNG или PDF до 10 МБ.")
                return
            if content or _media:
                if not add_support_message(
                    ticket_id=int(ticket['ticket_id']),
                    sender='admin',
                    content=content,
                    media=_media,
                ):
                    await message.answer("Не удалось сохранить ответ. Проверьте статус тикета.")
                    return
            else:
                return
            header = await bot.send_message(
                chat_id=user_id,
                text=f"💬 Ответ поддержки по тикету #{ticket['ticket_id']}"
            )
            try:
                await bot.copy_message(
                    chat_id=user_id,
                    from_chat_id=message.chat.id,
                    message_id=message.message_id,
                    reply_to_message_id=header.message_id
                )
            except Exception:
                if content:
                    await bot.send_message(chat_id=user_id, text=escape(content))
                else:
                    await message.answer("Не удалось доставить вложение пользователю.")
        except Exception as e:
            logger.warning(f"Не удалось передать сообщение темы форума: {e}")
            await message.answer("Не удалось передать ответ пользователю.")

    @router.callback_query(F.data.regexp(r"^support_(close|confirm)_\d{1,19}$"), F.message.chat.type == "private")
    async def support_close_ticket_handler(callback: types.CallbackQuery, bot: Bot, state: FSMContext):
        await callback.answer()
        ticket_id = int(callback.data.split("_")[-1])
        ticket = _owned(callback.from_user.id, ticket_id)
        if not ticket:
            await callback.message.edit_text("Тикет не найден или доступ запрещён.")
            return
        if ticket.get('status') != 'open':
            await callback.message.edit_text("Тикет уже закрыт.")
            return
        if callback.data.startswith("support_close_"):
            await state.clear()
            await state.update_data(confirm_close=ticket_id)
            await callback.message.edit_text(
                f"Закрыть тикет #{ticket_id}?",
                reply_markup=keyboard(button("Да, закрыть", f"support_confirm_{ticket_id}"),
                                      button("Отмена", f"support_view_{ticket_id}")),
            )
            return
        if (await state.get_data()).get("confirm_close") != ticket_id:
            await callback.message.edit_text(
                "Подтверждение устарело. Откройте тикет ещё раз.",
                reply_markup=keyboard(button("К тикету", f"support_view_{ticket_id}")),
            )
            return
        ok = set_ticket_status(ticket_id, 'closed')
        if ok:
            await state.clear()
            try:
                forum_chat_id = ticket.get('forum_chat_id')
                thread_id = ticket.get('message_thread_id') or getattr(callback.message, 'message_thread_id', None)
                if forum_chat_id and thread_id:
                    try:
                        username = (callback.from_user.username and f"@{callback.from_user.username}") or callback.from_user.full_name or str(callback.from_user.id)
                        await bot.send_message(
                            chat_id=int(forum_chat_id),
                            text=f"✅ Пользователь {escape(username)} закрыл тикет #{ticket_id}.",
                            message_thread_id=int(thread_id)
                        )
                        await bot.send_message(
                            chat_id=int(forum_chat_id),
                            text="Панель управления тикетом:",
                            message_thread_id=int(thread_id),
                            reply_markup=_admin_actions_kb(ticket_id)
                        )
                    except Exception:
                        pass
                    try:
                        await bot.close_forum_topic(chat_id=int(forum_chat_id), message_thread_id=int(thread_id))
                    except Exception:
                        pass
            except Exception as e:
                logger.warning(f"Не удалось закрыть тему форума для тикета {ticket_id} из бота: {e}")
            await callback.message.edit_text("✅ Тикет закрыт.", reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="⬅️ К списку", callback_data="support_my_tickets")]]))
            try:
                await callback.message.answer("Меню поддержки:", reply_markup=menu())
            except Exception:
                pass
        else:
            await callback.message.edit_text("❌ Не удалось закрыть тикет.")

    @router.callback_query(F.data.startswith("admin_close_"))
    async def admin_close_ticket(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket or ticket["status"] != "open":
            return
        ticket_id, forum_chat_id = ticket["ticket_id"], callback.message.chat.id
        if set_ticket_status(ticket_id, 'closed'):
            try:
                thread_id = ticket.get('message_thread_id') or getattr(callback.message, 'message_thread_id', None)
                if thread_id:
                    await bot.close_forum_topic(chat_id=forum_chat_id, message_thread_id=int(thread_id))
            except Exception:
                pass
            try:
                await callback.message.edit_text(
                    f"✅ Тикет #{ticket_id} закрыт.",
                    reply_markup=_admin_actions_kb(ticket_id)
                )
            except TelegramBadRequest as e:
                if "message is not modified" in str(e):
                    await callback.answer("Без изменений", show_alert=False)
                else:
                    raise
            try:
                user_id = int(ticket.get('user_id'))
                await bot.send_message(chat_id=user_id, text=f"✅ Ваш тикет #{ticket_id} был закрыт администратором. Спасибо за обращение!")
            except Exception:
                pass
        else:
            await callback.message.answer("❌ Не удалось закрыть тикет.")

    @router.callback_query(F.data.startswith("admin_reopen_"))
    async def admin_reopen_ticket(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket or ticket["status"] != "closed":
            return
        ticket_id, forum_chat_id = ticket["ticket_id"], callback.message.chat.id
        if _get_latest_open_ticket(ticket["user_id"]):
            await callback.message.answer("У пользователя уже есть другое открытое обращение.")
            return
        if set_ticket_status(ticket_id, 'open'):
            try:
                thread_id = ticket.get('message_thread_id') or getattr(callback.message, 'message_thread_id', None)
                if thread_id:
                    await bot.reopen_forum_topic(chat_id=forum_chat_id, message_thread_id=int(thread_id))
            except Exception:
                pass
            try:
                await callback.message.edit_text(
                    f"🔓 Тикет #{ticket_id} переоткрыт.",
                    reply_markup=_admin_actions_kb(ticket_id)
                )
            except TelegramBadRequest as e:
                if "message is not modified" in str(e):
                    await callback.answer("Без изменений", show_alert=False)
                else:
                    raise
            try:
                user_id = int(ticket.get('user_id'))
                await bot.send_message(chat_id=user_id, text=f"🔓 Ваш тикет #{ticket_id} был переоткрыт администратором. Вы можете продолжить переписку.")
            except Exception:
                pass
        else:
            await callback.message.answer("❌ Не удалось переоткрыть тикет.")

    @router.callback_query(F.data.startswith("admin_delete_"))
    async def admin_delete_ticket(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        ticket_id, forum_chat_id = ticket["ticket_id"], callback.message.chat.id

        try:
            await callback.message.edit_text(
                f"🗑 Удаляю тикет #{ticket_id}..."
            )
        except Exception:

            pass


        try:
            thread_id = ticket.get('message_thread_id') or getattr(callback.message, 'message_thread_id', None)
            if thread_id:
                try:
                    await bot.delete_forum_topic(chat_id=forum_chat_id, message_thread_id=int(thread_id))
                except Exception:
                    try:
                        await bot.close_forum_topic(chat_id=forum_chat_id, message_thread_id=int(thread_id))
                    except Exception:
                        pass
        except Exception:
            pass


        ok = delete_ticket(ticket_id)
        if ok:

            try:
                await callback.answer(f"🗑 Тикет #{ticket_id} удалён.", show_alert=False)
            except Exception:
                pass
        else:
            try:
                await callback.answer("❌ Не удалось удалить тикет.", show_alert=True)
            except Exception:
                pass

    @router.callback_query(F.data.startswith("admin_star_"))
    async def admin_toggle_star(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        ticket_id = ticket["ticket_id"]
        subject = (ticket.get('subject') or '').strip()
        is_starred = subject.startswith("⭐ ")
        if is_starred:
            base_subject = subject[2:].strip()
            new_subject = base_subject if base_subject else "Обращение без темы"
        else:
            base_subject = subject if subject else "Обращение без темы"
            new_subject = f"⭐ {base_subject}"
        if update_ticket_subject(ticket_id, new_subject):
            try:
                thread_id = ticket.get('message_thread_id')
                if thread_id and ticket.get('forum_chat_id'):
                    user_id = int(ticket.get('user_id')) if ticket.get('user_id') else None
                    author_tag = None
                    if user_id:
                        try:
                            user = await bot.get_chat(user_id)
                            username = getattr(user, 'username', None)
                            author_tag = f"@{username}" if username else f"ID {user_id}"
                        except Exception:
                            author_tag = f"ID {user_id}"
                    else:
                        author_tag = "пользователь"
                    subj_full = (new_subject or 'Обращение без темы')
                    is_star2 = subj_full.strip().startswith('⭐')
                    display_subj2 = (subj_full.lstrip('⭐️ ').strip() if is_star2 else subj_full)
                    trimmed = display_subj2[:40]
                    important_prefix2 = '🔴 Важно: ' if is_star2 else ''
                    topic_name = f"#{ticket_id} {important_prefix2}{trimmed} • от {author_tag}"
                    await bot.edit_forum_topic(chat_id=int(ticket['forum_chat_id']), message_thread_id=int(thread_id), name=topic_name)
            except Exception:
                pass
            try:
                thread_id = ticket.get('message_thread_id')
                forum_chat_id = ticket.get('forum_chat_id')
                if thread_id and forum_chat_id:
                    state_text = "включена" if not is_starred else "снята"
                    msg = await bot.send_message(
                        chat_id=int(forum_chat_id),
                        message_thread_id=int(thread_id),
                        text=f"⭐ Важность {state_text} для тикета #{ticket_id}."
                    )
                    if not is_starred:
                        try:
                            await bot.pin_chat_message(chat_id=int(forum_chat_id), message_id=msg.message_id, disable_notification=True)
                        except Exception:
                            pass
                    else:
                        try:
                            await bot.unpin_all_forum_topic_messages(chat_id=int(forum_chat_id), message_thread_id=int(thread_id))
                        except Exception:
                            pass
            except Exception:
                pass
            state_text = "включена" if not is_starred else "снята"
            await callback.message.answer(f"⭐ Пометка важности {state_text}. Название темы обновлено.")
        else:
            await callback.message.answer("❌ Не удалось обновить тему тикета.")

    @router.callback_query(F.data.startswith("admin_user_"))
    async def admin_show_user(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        user_id = int(ticket.get('user_id'))
        mention_link = f"tg://user?id={user_id}"
        username = None
        try:
            user = await bot.get_chat(user_id)
            username = getattr(user, 'username', None)
        except Exception:
            pass
        text = f"👤 Пользователь тикета\nID: <code>{user_id}</code>\n"
        if username:
            text += f"Username: @{escape(username)}\n"
        await callback.message.answer(text + f"Ссылка: {mention_link}")

    def _support_contact_markup() -> types.InlineKeyboardMarkup | None:
        support = (get_setting("support_bot_username") or get_setting("support_user") or "").strip()
        if not support:
            return None
        url: str | None = None
        if support.startswith("@"):
            url = f"tg://resolve?domain={support[1:]}"
        elif support.startswith("tg://"):
            url = support
        elif support.startswith("http://") or support.startswith("https://"):
            try:
                part = support.split("/")[-1].split("?")[0]
                if part:
                    url = f"tg://resolve?domain={part}"
                else:
                    url = support
            except Exception:
                url = support
        else:
            url = f"tg://resolve?domain={support}"
        if not url:
            return None
        return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="🆘 Написать в поддержку", url=url)]])

    async def _notify_user_about_ban(bot: Bot, user_id: int, text: str) -> None:
        try:
            markup = _support_contact_markup()
            if markup:
                await bot.send_message(user_id, text, reply_markup=markup)
            else:
                await bot.send_message(user_id, text)
        except Exception:
            pass

    @router.callback_query(F.data.startswith("admin_ban_user_"))
    async def admin_ban_user(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        ticket_id = ticket["ticket_id"]
        try:
            user_id = int(ticket.get('user_id'))
        except Exception:
            await callback.message.answer("❌ Не удалось определить пользователя тикета.")
            return
        try:
            ban_user(user_id)
        except Exception:
            await callback.message.answer("❌ Не удалось забанить пользователя.")
            return
        await callback.message.answer(f"🚫 Пользователь {user_id} забанен.")

        await _notify_user_about_ban(bot, user_id, "🚫 Ваш аккаунт был заблокирован администратором. Если это ошибка — свяжитесь с поддержкой.")
        try:
            await callback.message.edit_reply_markup(reply_markup=_admin_actions_kb(ticket_id))
        except TelegramBadRequest:
            pass

    @router.callback_query(F.data.startswith("admin_unban_user_"))
    async def admin_unban_user(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        ticket_id = ticket["ticket_id"]
        try:
            user_id = int(ticket.get('user_id'))
        except Exception:
            await callback.message.answer("❌ Не удалось определить пользователя тикета.")
            return
        try:
            unban_user(user_id)
        except Exception:
            await callback.message.answer("❌ Не удалось разбанить пользователя.")
            return
        await callback.message.answer(f"✅ Пользователь {user_id} разбанен.")

        try:
            await bot.send_message(user_id, "✅ Ваш аккаунт был разблокирован. Вы снова можете пользоваться ботом.")
        except Exception:
            pass
        try:
            await callback.message.edit_reply_markup(reply_markup=_admin_actions_kb(ticket_id))
        except TelegramBadRequest:
            pass

    @router.callback_query(F.data.startswith("admin_note_"))
    async def admin_note_prompt(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        await state.update_data(note_ticket_id=ticket["ticket_id"])
        await state.set_state(AdminDialog.waiting_for_note)
        await callback.message.answer("📝 Отправьте внутреннюю заметку одним сообщением. Она не будет отправлена пользователю.")

    @router.callback_query(F.data.startswith("admin_notes_"))
    async def admin_list_notes(callback: types.CallbackQuery, bot: Bot):
        await callback.answer()
        ticket = await _admin_ticket(callback, bot)
        if not ticket:
            return
        ticket_id = ticket["ticket_id"]
        notes = [m for m in get_ticket_messages(ticket_id) if m.get('sender') == 'note']
        if not notes:
            await callback.message.answer("🗒 Внутренних заметок пока нет.")
            return
        lines = [f"🗒 Заметки по тикету #{ticket_id}:"]
        for m in notes:
            created = m.get('created_at')
            content = (m.get('content') or '').strip()
            lines.append(f"— ({created})\n{content}")
        text = "\n\n".join(lines)
        await callback.message.answer(escape(text))

    async def admin_note_receive(message: types.Message, state: FSMContext):
        data = await state.get_data()
        ticket_id = data.get('note_ticket_id')
        if not ticket_id:
            await message.answer("❌ Не найден контекст тикета для заметки.")
            await state.clear()
            return
        author_id = message.from_user.id if message.from_user else None
        username = None
        if message.from_user:
            if message.from_user.username:
                username = f"@{message.from_user.username}"
            else:
                username = message.from_user.full_name or str(author_id)
        note_body = (message.text or message.caption or '').strip()
        note_text = f"[Заметка от {username} (ID: {author_id})]\n{note_body}" if author_id else note_body
        if not add_support_message(int(ticket_id), sender='note', content=note_text):
            await message.answer("Не удалось сохранить заметку. Попробуйте ещё раз.")
            return
        await message.answer("📝 Внутренняя заметка сохранена.")
        await state.clear()

    @router.message(F.chat.type == "private")
    async def relay_user_message_to_forum(message: types.Message, bot: Bot, state: FSMContext):
        user_id = message.from_user.id
        ticket = _get_latest_open_ticket(user_id)
        if not ticket or ticket["user_id"] != user_id:
            await _begin(message.answer, state, user_id)
            return
        ticket_id = ticket["ticket_id"]
        _media = await _save_ticket_media(bot, message, ticket_id)
        await _reply(bot, message, state, ticket_id, media=_media)

    return router
