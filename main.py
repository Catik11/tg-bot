import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, ChatPermissions
from aiogram.filters import Command
from aiogram.enums import ParseMode

BOT_TOKEN = "8825555781:AAHOW807VPcGymqCO-sDt_yhMtMV2a-hzzs"

# Антиспам: если пользователь отправит SPAM_LIMIT сообщений за SPAM_TIME секунд — мут
SPAM_LIMIT = 5
SPAM_TIME = 10
MUTE_DURATION = 10  # минут

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

user_messages: dict = defaultdict(list)  # {user_id: [(datetime, message_id), ...]}
muting_now: set = set()  # пользователи, которые уже обрабатываются
mute_counts: dict = defaultdict(int)  # сколько раз замучен за спам

# Длительность мута по числу нарушений: 1й — 10 мин, 2й — 30, 3й — 60, 4й и далее — 24ч
MUTE_STEPS = [10, 30, 60, 1440]


def is_admin(status: str) -> bool:
    return status in ("administrator", "creator")


def mention(user) -> str:
    return f'<a href="tg://user?id={user.id}">{user.first_name}</a>'


@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def handle_message(message: Message):
    if not message.from_user:
        return

    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if is_admin(member.status):
        return

    # Антиспам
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
            message.chat.id,
            user_id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until
        )
        # Удаляем все спам-сообщения
        for _, msg_id in user_messages[user_id]:
            try:
                await bot.delete_message(message.chat.id, msg_id)
            except Exception:
                pass
        user_messages[user_id] = []
        muting_now.discard(user_id)

        # Таблица будущих мутов
        table_rows = ""
        for i, step in enumerate(MUTE_STEPS, start=1):
            marker = "◀️" if i == count else ""
            duration = f"{step} мин." if step < 1440 else "24 часа"
            table_rows += f"\n  #{i} — {duration} {marker}"

        logging.info(
            f"СПАМ | {message.from_user.full_name} (id={user_id}) | "
            f"нарушение #{count} | мут {minutes} мин. | чат {message.chat.id}"
        )

        await bot.send_message(
            message.chat.id,
            f"🔇 {mention(message.from_user)}, ты замучен за флуд.\n\n"
            f"<b>Нарушение #{count}</b> — мут на <b>{minutes} мин.</b>\n"
            f"Сообщения удалены.\n\n"
            f"📋 <b>Шкала наказаний:</b>{table_rows}",
            message_thread_id=message.message_thread_id,
            parse_mode=ParseMode.HTML
        )



@dp.message(Command("mute"))
async def mute_user(message: Message):
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if not is_admin(member.status):
        return
    if not message.reply_to_message:
        await message.reply("↩️ Ответь на сообщение пользователя командой /mute [минуты]")
        return
    target = message.reply_to_message.from_user
    args = message.text.split()
    minutes = 60
    if len(args) > 1:
        try:
            minutes = int(args[1])
        except ValueError:
            pass
    until = datetime.now() + timedelta(minutes=minutes)
    await bot.restrict_chat_member(
        message.chat.id,
        target.id,
        permissions=ChatPermissions(can_send_messages=False),
        until_date=until
    )
    logging.info(
        f"МУТ | {target.full_name} (id={target.id}) | {minutes} мин. | "
        f"администратор: {message.from_user.full_name} | чат {message.chat.id}"
    )
    await message.reply_to_message.reply(
        f"🔇 {mention(target)}, ты замучен на {minutes} мин.",
        parse_mode=ParseMode.HTML
    )


@dp.message(Command("unmute"))
async def unmute_user(message: Message):
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    if not is_admin(member.status):
        return
    if not message.reply_to_message:
        await message.reply("↩️ Ответь на сообщение пользователя командой /unmute")
        return
    target = message.reply_to_message.from_user
    await bot.restrict_chat_member(
        message.chat.id,
        target.id,
        permissions=ChatPermissions(
            can_send_messages=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
            can_invite_users=True
        )
    )
    logging.info(
        f"РАЗМУТ | {target.full_name} (id={target.id}) | "
        f"администратор: {message.from_user.full_name} | чат {message.chat.id}"
    )
    await message.reply_to_message.reply(
        f"🔊 {mention(target)}, ты размучен.",
        parse_mode=ParseMode.HTML
    )



async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    print("Бот-модератор запущен...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
