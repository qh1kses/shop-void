import asyncio
import logging
import os
import aiosqlite
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods import TelegramMethod
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {7672885208}
DB_PATH = "stars_gifts.db"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


class TopupState(StatesGroup):
    waiting_stars = State()


class AdminState(StatesGroup):
    waiting_stars_target = State()
    waiting_broadcast = State()


class _GetAvailableGifts(TelegramMethod[dict]):
    __returning__ = dict

    def __api_method__(self) -> str:
        return "getAvailableGifts"


class _SendGift(TelegramMethod[bool]):
    __returning__ = bool
    user_id: int
    gift_id: str
    text: str | None = None
    pay_for_upgrade: bool | None = None

    def __api_method__(self) -> str:
        return "sendGift"


async def fetch_available_gifts() -> list[dict]:
    data = await bot._session.make_request(bot, method=_GetAvailableGifts())
    return data.get("gifts", [])


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                stars_balance INTEGER DEFAULT 0,
                gifts_bought INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                gift_id TEXT NOT NULL,
                price_stars INTEGER NOT NULL,
                status TEXT DEFAULT 'paid'
            )
        """)
        await db.commit()


async def get_user(user_id: int) -> tuple[int, int, int]:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        await db.commit()
        async with db.execute(
            "SELECT user_id, stars_balance, gifts_bought FROM users WHERE user_id = ?",
            (user_id,),
        ) as cur:
            return await cur.fetchone()


def main_kb(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="🎁 Каталог подарков за ⭐", callback_data="gifts_shop")],
        [
            InlineKeyboardButton(text="⭐ Пополнить звёзды", callback_data="topup_menu"),
            InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
        ],
    ]
    if is_admin(user_id):
        rows.append([InlineKeyboardButton(text="🛠 Админка", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="⭐ Выдать/списать звёзды", callback_data="admin_stars")],
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="◀️ В меню", callback_data="start_back")],
    ])


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    uid, stars, bought = await get_user(message.from_user.id)
    await message.answer(
        "✨ <b>Магазин подарков за Telegram Stars</b>\n\n"
        f"⭐ Ваш баланс в боте: <b>{stars}</b>\n"
        f"🎁 Куплено подарков: <b>{bought}</b>\n\n"
        "Пополните баланс звёздами через Telegram и выберите подарок.",
        reply_markup=main_kb(uid),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "start_back")
async def cb_start_back(callback: CallbackQuery, state: FSMContext):
    await cmd_start(callback.message, state)
    await callback.answer()


@dp.callback_query(F.data == "profile")
async def cb_profile(callback: CallbackQuery):
    uid, stars, bought = await get_user(callback.from_user.id)
    await callback.message.edit_text(
        f"👤 ID: <code>{uid}</code>\n⭐ Баланс: <b>{stars}</b>\n🎁 Куплено: <b>{bought}</b>",
        reply_markup=main_kb(uid),
        parse_mode="HTML",
    )
    await callback.answer()


# --- ПОПОЛНЕНИЕ ЗВЁЗДАМИ (XTR) ---
@dp.callback_query(F.data == "topup_menu")
async def cb_topup_menu(callback: CallbackQuery, state: FSMContext):
    await state.set_state(TopupState.waiting_stars)
    await callback.message.answer(
        "Введите количество ⭐ для пополнения (например, <code>50</code>):",
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(TopupState.waiting_stars)
async def process_topup_amount(message: Message, state: FSMContext):
    try:
        amount = int(message.text.strip())
        if amount < 1:
            raise ValueError
    except ValueError:
        return await message.answer("Нужно целое число от 1.")

    await state.clear()
    await message.answer_invoice(
        title="Пополнение баланса звёзд",
        description=f"Зачисление {amount} ⭐ на баланс внутри бота",
        payload=f"topup:{amount}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"{amount} Stars", amount=amount)],
    )


@dp.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await pre_checkout_query.answer(ok=True)


@dp.message(F.successful_payment)
async def on_successful_payment(message: Message):
    payload = message.successful_payment.invoice_payload
    amount = message.successful_payment.total_amount
    if payload.startswith("topup:"):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (message.from_user.id,))
            await db.execute(
                "UPDATE users SET stars_balance = stars_balance + ? WHERE user_id = ?",
                (amount, message.from_user.id),
            )
            await db.commit()
        await message.answer(
            f"✅ Начислено <b>{amount} ⭐</b>!",
            reply_markup=main_kb(message.from_user.id),
            parse_mode="HTML",
        )


# --- КАТАЛОГ И ПОКУПКА ---
@dp.callback_query(F.data == "gifts_shop")
async def cb_gifts_shop(callback: CallbackQuery):
    try:
        gifts = await fetch_available_gifts()
    except Exception as e:
        logging.exception("getAvailableGifts failed")
        return await callback.answer(f"Ошибка каталога: {e}", show_alert=True)

    rows = []
    for g in gifts[:12]:
        gid = g.get("id")
        stars = g.get("star_count", 0)
        rem = g.get("remaining_count")
        label = f"🎁 {stars} ⭐" + (f" (ост. {rem})" if rem is not None else "")
        rows.append([InlineKeyboardButton(text=label, callback_data=f"buy_gift:{gid}:{stars}")])
    rows.append([InlineKeyboardButton(text="◀️ Назад", callback_data="start_back")])

    await callback.message.edit_text(
        "Выберите подарок (цена в ⭐):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("buy_gift:"))
async def cb_buy_gift(callback: CallbackQuery):
    _, gift_id, price_str = callback.data.split(":", 2)
    price = int(price_str)
    uid = callback.from_user.id

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,))
        async with db.execute("SELECT stars_balance FROM users WHERE user_id = ?", (uid,)) as cur:
            row = await cur.fetchone()
        balance = row[0] if row else 0
        if balance < price:
            return await callback.answer(f"Не хватает ⭐ ({balance}/{price})", show_alert=True)

        await db.execute(
            "UPDATE users SET stars_balance = stars_balance - ? WHERE user_id = ?",
            (price, uid),
        )
        await db.commit()

    try:
        sent = await bot(
            _SendGift(
                user_id=uid,
                gift_id=gift_id,
                text="Спасибо за покупку!",
                pay_for_upgrade=False,
            )
        )
        if not sent:
            raise RuntimeError("sendGift returned False")
    except Exception as e:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET stars_balance = stars_balance + ? WHERE user_id = ?",
                (price, uid),
            )
            await db.commit()
        logging.exception("sendGift failed")
        return await callback.answer(f"Не удалось отправить подарок: {e}", show_alert=True)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET gifts_bought = gifts_bought + 1 WHERE user_id = ?", (uid,))
        await db.execute(
            "INSERT INTO orders (user_id, gift_id, price_stars, status) VALUES (?, ?, ?, 'sent')",
            (uid, gift_id, price),
        )
        await db.commit()

    await callback.message.answer(f"🎉 Подарок отправлен! Списано {price} ⭐.")
    await callback.answer()


# --- АДМИН-РЕЖИМ (7672885208) ---
@dp.callback_query(F.data == "admin_panel")
async def cb_admin_panel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Нет доступа.", show_alert=True)
    await state.clear()
    await callback.message.edit_text(
        "🛠 <b>Админ-панель</b>\n\n"
        "Команды:\n"
        "• <code>/setstars &lt;user_id&gt; &lt;delta&gt;</code> — прибавить/снять ⭐\n"
        "• <code>/giftuser &lt;user_id&gt; &lt;gift_id&gt;</code> — отправить подарок от бота",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def cb_admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Нет доступа.", show_alert=True)
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*), COALESCE(SUM(stars_balance), 0), COALESCE(SUM(gifts_bought), 0) FROM users") as cur:
            users_cnt, sum_stars, sum_gifts = await cur.fetchone()
        async with db.execute("SELECT COUNT(*) FROM orders") as cur:
            (orders_cnt,) = await cur.fetchone()
    await callback.message.edit_text(
        "📊 <b>Статистика</b>\n"
        f"• Пользователей: <b>{users_cnt}</b>\n"
        f"• Сумма ⭐ на балансах: <b>{sum_stars}</b>\n"
        f"• Заказов: <b>{orders_cnt}</b>\n"
        f"• Выдано подарков: <b>{sum_gifts}</b>",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_stars")
async def cb_admin_stars(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Нет доступа.", show_alert=True)
    await state.set_state(AdminState.waiting_stars_target)
    await callback.message.answer(
        "Введите <code>user_id дельта</code> (например, <code>123456789 100</code> или <code>123456789 -50</code>):",
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(AdminState.waiting_stars_target)
async def process_admin_stars(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        uid_s, delta_s = message.text.split()
        uid, delta = int(uid_s), int(delta_s)
    except ValueError:
        return await message.answer("Формат: <code>user_id дельта</code>", parse_mode="HTML")

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,))
        await db.execute(
            "UPDATE users SET stars_balance = MAX(0, stars_balance + ?) WHERE user_id = ?",
            (delta, uid),
        )
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Баланс <code>{uid}</code> изменён на {delta:+d} ⭐.", parse_mode="HTML")


@dp.message(Command("setstars"))
async def cmd_setstars(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) != 3:
        return await message.answer("Использование: /setstars <user_id> <delta>")
    try:
        uid, delta = int(parts[1]), int(parts[2])
    except ValueError:
        return await message.answer("Нужны целые числа.")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,))
        await db.execute(
            "UPDATE users SET stars_balance = MAX(0, stars_balance + ?) WHERE user_id = ?",
            (delta, uid),
        )
        await db.commit()
    await message.answer(f"✅ Баланс <code>{uid}</code> изменён на {delta:+d} ⭐.", parse_mode="HTML")


@dp.message(Command("giftuser"))
async def cmd_giftuser(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) != 3:
        return await message.answer("Использование: /giftuser <user_id> <gift_id>")
    try:
        uid = int(parts[1])
    except ValueError:
        return await message.answer("user_id должен быть числом.")
    gift_id = parts[2].strip()
    try:
        ok = await bot(_SendGift(user_id=uid, gift_id=gift_id, text="Подарок от админа!"))
        if not ok:
            raise RuntimeError("sendGift returned False")
    except Exception as e:
        return await message.answer(f"❌ Ошибка отправки: {e}")
    await message.answer(f"✅ Подарок <code>{gift_id}</code> отправлен <code>{uid}</code>.", parse_mode="HTML")


@dp.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Нет доступа.", show_alert=True)
    await state.set_state(AdminState.waiting_broadcast)
    await callback.message.answer("Отправьте текст рассылки:")
    await callback.answer()


@dp.message(AdminState.waiting_broadcast)
async def process_admin_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users") as cur:
            rows = await cur.fetchall()
    sent, failed = 0, 0
    for (uid,) in rows:
        try:
            await bot.send_message(uid, message.text)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1
    await state.clear()
    await message.answer(f"📣 Рассылка завершена: отправлено {sent}, ошибок {failed}.")


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Задайте BOT_TOKEN в переменных окружения")
    await init_db()
    await bot.set_my_commands([BotCommand(command="start", description="Меню")])
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
