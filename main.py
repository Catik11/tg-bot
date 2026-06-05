import asyncio
import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.types import (Message, ChatPermissions, ChatMemberUpdated,
                           CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton)
from aiogram.filters import Command, ChatMemberUpdatedFilter, JOIN_TRANSITION
from aiogram.enums import ParseMode, ChatType
from aiogram.utils.keyboard import InlineKeyboardBuilder

CHATS_FILE = "known_chats.json"

BOT_TOKEN = os.environ["BOT_TOKEN"]

SPAM_LIMIT = 5
SPAM_TIME = 10
MUTE_STEPS = [10, 30, 60, 1440]
MAX_LOGS = 50

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
BOT_ID: int = 0  # заполняется при старте

user_messages: dict = defaultdict(list)
muting_now: set = set()
mute_counts: dict = defaultdict(int)

# {chat_id: {user_id: {"name": str, "until": datetime}}}
muted_users: dict = defaultdict(dict)

# {chat_id: ["строка лога", ...]} последние MAX_LOGS записей
action_logs: dict = defaultdict(list)

# {chat_id: chat_title}
known_chats: dict = {}

# {user_id: ...} — состояние диалога в личке
waiting_state: dict = {}

# {username_lower: user_id} и {user_id: full_name} — кэш участников
username_to_id: dict = {}
userid_to_name: dict = {}


def save_chats():
    with open(CHATS_FILE, "w") as f:
        json.dump({str(k): v for k, v in known_chats.items()}, f)


def load_chats():
    if os.path.exists(CHATS_FILE):
        with open(CHATS_FILE) as f:
            data = json.load(f)
            for k, v in data.items():
                known_chats[int(k)] = v


def register_chat(chat_id: int, title: str):
    if chat_id not in known_chats:
        known_chats[chat_id] = title
        save_chats()
    elif known_chats[chat_id] != title:
        known_chats[chat_id] = title
        save_chats()


def is_admin(status: str) -> bool:
    return status in ("administrator", "creator")


def mention(user) -> str:
    return f'<a href="tg://user?id={user.id}">{user.first_name}</a>'


def add_log(chat_id: int, text: str):
    ts = datetime.now().strftime("%d.%m %H:%M")
    entry = f"[{ts}] {text}"
    action_logs[chat_id].append(entry)
    if len(action_logs[chat_id]) > MAX_LOGS:
        action_logs[chat_id].pop(0)
    logging.info(f"чат {chat_id} | {text}")


def muted_list_text(chat_id: int) -> str:
    now = datetime.now()
    active = {
        uid: info for uid, info in muted_users[chat_id].items()
        if info["until"] > now
    }
    # Очищаем устаревшие
    muted_users[chat_id] = active
    if not active:
        return "Замученных пользователей нет."
    lines = []
    for uid, info in active.items():
        remaining = info["until"] - now
        mins = int(remaining.total_seconds() // 60)
        lines.append(f"• {info['name']} — ещё {mins} мин.")
    return "🔇 <b>Замученные:</b>\n" + "\n".join(lines)


async def get_target(message: Message):
    args = message.text.split()
    if message.reply_to_message:
        target = message.reply_to_message.from_user
        minutes = int(args[1]) if len(args) > 1 and args[1].isdigit() else 60
        return target, minutes
    username = next((a for a in args[1:] if a.startswith("@")), None)
    if username:
        uname = username.lstrip("@").lower()
        minutes_arg = next((a for a in args[1:] if a.isdigit()), None)
        minutes = int(minutes_arg) if minutes_arg else 60
        # Сначала ищем в кэше
        user_id = username_to_id.get(uname)
        if user_id:
            try:
                member = await bot.get_chat_member(message.chat.id, user_id)
                return member.user, minutes
            except Exception:
                pass
        # Пробуем через Telegram API
        try:
            member = await bot.get_chat_member(message.chat.id, f"@{uname}")
            return member.user, minutes
        except Exception:
            pass
        await message.reply(
            f"❌ Пользователь @{uname} не найден.\n"
            f"Он должен написать хотя бы одно сообщение в чате, чтобы бот его запомнил."
        )
        return None, None
    return None, None


# ─── Бот добавлен в чат ──────────────────────────────────────────────────────

@dp.my_chat_member(ChatMemberUpdatedFilter(JOIN_TRANSITION))
async def bot_added(event: ChatMemberUpdated):
    if event.chat.type in ("group", "supergroup"):
        register_chat(event.chat.id, event.chat.title or str(event.chat.id))


# ─── Группы: трекинг чатов и антиспам ───────────────────────────────────────

@dp.message(F.chat.type.in_({"group", "supergroup"}), ~F.text.startswith("/"))
async def handle_message(message: Message):
    if not message.from_user:
        return

    # Запоминаем чат и пользователя
    register_chat(message.chat.id, message.chat.title or str(message.chat.id))
    user = message.from_user
    if user.username:
        username_to_id[user.username.lower()] = user.id
    userid_to_name[user.id] = user.full_name

    member = await bot.get_chat_member(message.chat.id, user.id)
    if is_admin(member.status):
        return

    # Не трогаем самого бота
    if user.id == BOT_ID:
        return

    user_id = message.from_user.id
    now = datetime.now()
    user_messages[user_id] = [
        (t, mid) for t, mid in user_messages[user_id]
        if now - t < timedelta(seconds=SPAM_TIME)
    ]
    user_messages[user_id].append((now, message.message_id))

    if len(user_messages[user_id]) >= SPAM_LIMIT and user_id not in muting_now:
        muting_now.add(user_id)
        mute_counts[user_id] += 1
        count = mute_counts[user_id]
        minutes = MUTE_STEPS[min(count - 1, len(MUTE_STEPS) - 1)]
        until = now + timedelta(minutes=minutes)

        await bot.restrict_chat_member(
            message.chat.id, user_id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until
        )

        muted_users[message.chat.id][user_id] = {
            "name": message.from_user.full_name,
            "until": until
        }

        for _, msg_id in user_messages[user_id]:
            try:
                await bot.delete_message(message.chat.id, msg_id)
            except Exception:
                pass

        user_messages[user_id] = []
        muting_now.discard(user_id)

        add_log(message.chat.id,
                f"СПАМ | {message.from_user.full_name} (id={user_id}) | "
                f"нарушение #{count} | мут {minutes} мин.")

        table_rows = ""
        for i, step in enumerate(MUTE_STEPS, start=1):
            marker = "◀️" if i == count else ""
            duration = f"{step} мин." if step < 1440 else "24 часа"
            table_rows += f"\n  #{i} — {duration} {marker}"

        await bot.send_message(
            message.chat.id,
            f"🔇 {mention(message.from_user)}, ты замучен за флуд.\n\n"
            f"<b>Нарушение #{count}</b> — мут на <b>{minutes} мин.</b>\n"
            f"Сообщения удалены.\n\n"
            f"📋 <b>Шкала наказаний:</b>{table_rows}",
            message_thread_id=message.message_thread_id,
            parse_mode=ParseMode.HTML
        )


# ─── Команда /mute ───────────────────────────────────────────────────────────

@dp.message(Command("mute"))
async def mute_user(message: Message):
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if not is_admin(member.status):
        return
    target, minutes = await get_target(message)
    if not target:
        if not message.reply_to_message:
            await message.reply("Использование: /mute @username [минуты] или ответь на сообщение")
        return
    until = datetime.now() + timedelta(minutes=minutes)
    await bot.restrict_chat_member(
        message.chat.id, target.id,
        permissions=ChatPermissions(can_send_messages=False),
        until_date=until
    )
    muted_users[message.chat.id][target.id] = {"name": target.full_name, "until": until}
    add_log(message.chat.id,
            f"МУТ | {target.full_name} (id={target.id}) | {minutes} мин. | "
            f"админ: {message.from_user.full_name}")
    await message.reply(
        f"🔇 {mention(target)}, ты замучен на {minutes} мин.",
        parse_mode=ParseMode.HTML
    )


# ─── Команда /unmute ─────────────────────────────────────────────────────────

@dp.message(Command("unmute"))
async def unmute_user(message: Message):
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if not is_admin(member.status):
        return
    target, _ = await get_target(message)
    if not target:
        if not message.reply_to_message:
            await message.reply("Использование: /unmute @username или ответь на сообщение")
        return
    chat = await bot.get_chat(message.chat.id)
    default_permissions = chat.permissions or ChatPermissions(
        can_send_messages=True, can_send_audios=True,
        can_send_documents=True, can_send_photos=True,
        can_send_videos=True, can_send_video_notes=True,
        can_send_voice_notes=True, can_send_polls=True,
        can_send_other_messages=True, can_add_web_page_previews=True,
        can_invite_users=True,
    )
    await bot.restrict_chat_member(message.chat.id, target.id, permissions=default_permissions)
    muted_users[message.chat.id].pop(target.id, None)
    add_log(message.chat.id,
            f"РАЗМУТ | {target.full_name} (id={target.id}) | "
            f"админ: {message.from_user.full_name}")
    await message.reply(
        f"🔊 {mention(target)}, ты размучен.",
        parse_mode=ParseMode.HTML
    )


# ─── Команда /muted (список замученных в группе) ─────────────────────────────

@dp.message(Command("muted"))
async def show_muted(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        return
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if not is_admin(member.status):
        return
    await message.reply(muted_list_text(message.chat.id), parse_mode=ParseMode.HTML)


# ─── Личка с ботом ───────────────────────────────────────────────────────────

async def get_admin_chats(user_id: int) -> dict:
    admin_chats = {}
    for cid, title in known_chats.items():
        try:
            m = await bot.get_chat_member(cid, user_id)
            if is_admin(m.status):
                admin_chats[cid] = title
        except Exception:
            pass
    return admin_chats


def chats_keyboard(admin_chats: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for cid, title in admin_chats.items():
        builder.button(text=title, callback_data=f"chat:{cid}")
    builder.adjust(1)
    return builder.as_markup()


def chat_menu_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔇 Замученные", callback_data=f"muted:{chat_id}")
    builder.button(text="📝 Логи",       callback_data=f"logs:{chat_id}")
    builder.button(text="🔄 Обновить",   callback_data=f"refresh:{chat_id}")
    builder.button(text="◀️ Назад",      callback_data="back")
    builder.adjust(2, 2)
    return builder.as_markup()


@dp.message(F.chat.type == ChatType.PRIVATE)
async def handle_private(message: Message):
    user_id = message.from_user.id
    if not known_chats:
        await message.answer("Бот ещё не состоит ни в одном чате.")
        return
    admin_chats = await get_admin_chats(user_id)
    if not admin_chats:
        await message.answer("Ты не являешься администратором ни в одном из чатов где состоит бот.")
        return
    await message.answer("Выбери чат:", reply_markup=chats_keyboard(admin_chats))


# ─── Колбэки личного чата ─────────────────────────────────────────────────────

@dp.callback_query(F.data == "back")
async def cb_back(call: CallbackQuery):
    user_id = call.from_user.id
    admin_chats = await get_admin_chats(user_id)
    if not admin_chats:
        await call.message.edit_text("Нет доступных чатов.")
        return
    await call.message.edit_text("Выбери чат:", reply_markup=chats_keyboard(admin_chats))
    await call.answer()


@dp.callback_query(F.data.startswith("chat:"))
async def cb_chat(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    title = known_chats.get(chat_id, str(chat_id))
    await call.message.edit_text(
        f"📊 <b>{title}</b>\n\nЧто показать?",
        parse_mode=ParseMode.HTML,
        reply_markup=chat_menu_keyboard(chat_id)
    )
    await call.answer()


@dp.callback_query(F.data.startswith("muted:"))
async def cb_muted(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    title = known_chats.get(chat_id, str(chat_id))
    text = (f"📊 <b>{title}</b>\n\n"
            f"{muted_list_text(chat_id)}")
    await call.message.edit_text(text, parse_mode=ParseMode.HTML,
                                  reply_markup=chat_menu_keyboard(chat_id))
    await call.answer()


@dp.callback_query(F.data.startswith("logs:"))
async def cb_logs(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    title = known_chats.get(chat_id, str(chat_id))
    logs = action_logs.get(chat_id, [])
    logs_text = ("📝 <b>Последние действия:</b>\n" + "\n".join(logs[-20:])
                 if logs else "📝 Логов пока нет.")
    await call.message.edit_text(
        f"📊 <b>{title}</b>\n\n{logs_text}",
        parse_mode=ParseMode.HTML,
        reply_markup=chat_menu_keyboard(chat_id)
    )
    await call.answer()


@dp.callback_query(F.data.startswith("refresh:"))
async def cb_refresh(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    title = known_chats.get(chat_id, str(chat_id))
    logs = action_logs.get(chat_id, [])
    logs_text = ("📝 <b>Последние действия:</b>\n" + "\n".join(logs[-20:])
                 if logs else "📝 Логов пока нет.")
    text = (f"📊 <b>{title}</b>\n\n"
            f"{muted_list_text(chat_id)}\n\n{logs_text}")
    await call.message.edit_text(text, parse_mode=ParseMode.HTML,
                                  reply_markup=chat_menu_keyboard(chat_id))
    await call.answer("Обновлено ✅")


# ─── Запуск ──────────────────────────────────────────────────────────────────

async def main():
    global BOT_ID
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    load_chats()
    me = await bot.get_me()
    BOT_ID = me.id
    print(f"Бот-модератор запущен. Известные чаты: {list(known_chats.values())}")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
