import asyncio, os, random
from datetime import datetime, timezone

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    LabeledPrice, PreCheckoutQuery
)
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "7583362406"))
PRICE = int(os.getenv("PRICE_PER_TASK", "6"))
DB = os.getenv("DATABASE_PATH", "bot.sqlite3")

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


class SupportForm(StatesGroup):
    message = State()


class OrderForm(StatesGroup):
    quantity = State()
    description = State()


def esc(value):
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def db_exec(sql, args=()):
    async with aiosqlite.connect(DB) as db:
        await db.execute(sql, args)
        await db.commit()


async def db_one(sql, args=()):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(sql, args)
        row = await cur.fetchone()
        await cur.close()
        return row


async def init_db():
    async with aiosqlite.connect(DB) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          user_id INTEGER PRIMARY KEY, username TEXT, accepted_at TEXT,
          agreement_version TEXT, credits INTEGER NOT NULL DEFAULT 0,
          spent INTEGER NOT NULL DEFAULT 0, orders_count INTEGER NOT NULL DEFAULT 0,
          referred_by INTEGER
        );
        CREATE TABLE IF NOT EXISTS referrals(
          referrer_id INTEGER, referred_id INTEGER UNIQUE
        );
        CREATE TABLE IF NOT EXISTS milestones(
          user_id INTEGER, milestone INTEGER, PRIMARY KEY(user_id,milestone)
        );
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, quantity INTEGER,
          free_used INTEGER, stars_paid INTEGER, description TEXT,
          status TEXT DEFAULT 'В обработке', created_at TEXT
        );
        """)
        await db.commit()


async def ensure_user(user_id, username, referrer=None):
    row = await db_one("SELECT user_id FROM users WHERE user_id=?", (user_id,))
    if row:
        await db_exec("UPDATE users SET username=? WHERE user_id=?", (username, user_id))
        return
    if referrer == user_id:
        referrer = None
    await db_exec(
        "INSERT INTO users(user_id,username,referred_by) VALUES(?,?,?)",
        (user_id, username, referrer)
    )


async def main_menu(target):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Заказать задания", callback_data="order")],
        [
            InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
            InlineKeyboardButton(text="📦 История", callback_data="history")
        ],
        [InlineKeyboardButton(text="🔗 Пригласить друга", callback_data="ref")],
        [InlineKeyboardButton(text="💬 Поддержка", callback_data="support")]
    ])
    if isinstance(target, Message):
        await target.answer("Главное меню:", reply_markup=kb)
    else:
        await target.message.edit_text("Главное меню:", reply_markup=kb)


AGREEMENT = (
    "<b>Пользовательское соглашение</b>\n\n"
    "Бот принимает заказы на помощь с заданиями и показывает их статус. "
    "Для оформления заказа укажи количество заданий и кратко опиши задачу. "
    "Не отправляй пароли, одноразовые коды или данные для входа в аккаунты.\n\n"
    f"Оплата производится Telegram Stars. Цена — <b>{PRICE} ⭐ за одно задание</b>.\n\n"
    "Нажимая «Принимаю», ты соглашаешься с обработкой данных заказа "
    "для его выполнения и связи с тобой."
)


def agreement_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Принимаю соглашение", callback_data="agree")],
        [InlineKeyboardButton(text="❌ Не принимаю", callback_data="decline")]
    ])


async def show_captcha(target):
    emojis = ["🐶", "🍎", "🚗", "⭐", "🐱", "⚽"]
    chosen = random.choice(emojis)
    opts = random.sample(emojis, len(emojis))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=e, callback_data=f"cap:{e}:{chosen}") for e in opts[:3]],
        [InlineKeyboardButton(text=e, callback_data=f"cap:{e}:{chosen}") for e in opts[3:]]
    ])
    text = f"Проверка: нажми на смайлик {chosen}"
    if isinstance(target, Message):
        await target.answer(text, reply_markup=kb)
    else:
        await target.message.edit_text(text, reply_markup=kb)


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    parts = (message.text or "").split(maxsplit=1)
    referrer = None
    if len(parts) > 1 and parts[1].startswith("ref_"):
        try:
            referrer = int(parts[1][4:])
        except ValueError:
            pass
    await ensure_user(message.from_user.id, message.from_user.username, referrer)
    row = await db_one("SELECT accepted_at FROM users WHERE user_id=?", (message.from_user.id,))
    if not row or not row[0]:
        await message.answer(AGREEMENT, reply_markup=agreement_kb())
    else:
        await show_captcha(message)


@dp.callback_query(F.data == "agree")
async def agree(call: CallbackQuery):
    await db_exec(
        "UPDATE users SET accepted_at=?, agreement_version=? WHERE user_id=?",
        (datetime.now(timezone.utc).isoformat(), "1.0", call.from_user.id)
    )
    await call.answer("Согласие сохранено")
    await show_captcha(call)


@dp.callback_query(F.data == "decline")
async def decline(call: CallbackQuery):
    await call.answer("Без согласия пользоваться ботом нельзя.", show_alert=True)
    await call.message.edit_text("Ты не принял соглашение. Для начала отправь /start.")


@dp.callback_query(F.data.startswith("cap:"))
async def captcha(call: CallbackQuery):
    _, selected, chosen = call.data.split(":", 2)
    if selected != chosen:
        await call.answer("Не тот смайлик. Попробуй ещё раз.", show_alert=True)
        await show_captcha(call)
        return
    await call.answer("Проверка пройдена")
    await main_menu(call)


@dp.callback_query(F.data == "support")
async def support_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(SupportForm.message)
    await call.message.answer(
        "💬 Напиши сообщение для поддержки. Оно придёт администратору, "
        "а ответ поступит сюда же."
    )
    await call.answer()


@dp.message(SupportForm.message)
async def support_message(message: Message, state: FSMContext):
    body = (message.text or message.caption or "").strip()
    if not body:
        await message.answer("Пожалуйста, отправь текстовое сообщение.")
        return
    if len(body) > 3500:
        await message.answer("Сообщение слишком длинное. Максимум 3500 символов.")
        return
    username = f"@{message.from_user.username}" if message.from_user.username else "без username"
    await bot.send_message(
        ADMIN_ID,
        "💬 <b>Обращение в поддержку</b>\n"
        f"Пользователь: {esc(username)}\n"
        f"ID: <code>{message.from_user.id}</code>\n\n"
        f"{esc(body)}\n\n"
        f"Ответь командой: <code>/reply {message.from_user.id} текст</code>"
    )
    await message.answer("✅ Сообщение отправлено в поддержку. Ответ придёт сюда.")
    await state.clear()


@dp.message(Command("reply"))
async def support_reply(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Нет доступа.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: /reply ID сообщение")
        return
    try:
        await bot.send_message(
            int(parts[1]),
            f"💬 <b>Ответ поддержки</b>\n\n{esc(parts[2])}"
        )
        await message.answer("✅ Ответ отправлен пользователю.")
    except Exception:
        await message.answer("Не удалось отправить ответ. Возможно, пользователь заблокировал бота.")


@dp.callback_query(F.data == "order")
async def order_start(call: CallbackQuery, state: FSMContext):
    if not await accepted(call.from_user.id):
        await call.message.answer(AGREEMENT, reply_markup=agreement_kb())
        await call.answer()
        return
    await state.set_state(OrderForm.quantity)
    await call.message.answer("Сколько заданий нужно заказать? Отправь число от 1 до 1000.")
    await call.answer()


async def accepted(user_id):
    row = await db_one("SELECT accepted_at FROM users WHERE user_id=?", (user_id,))
    return bool(row and row[0])


@dp.message(OrderForm.quantity)
async def quantity(message: Message, state: FSMContext):
    try:
        q = int((message.text or "").strip())
    except Exception:
        q = 0
    if not 1 <= q <= 1000:
        await message.answer("Введи целое число от 1 до 1000.")
        return
    row = await db_one("SELECT credits FROM users WHERE user_id=?", (message.from_user.id,))
    credits = row[0] if row else 0
    free = min(q, credits)
    stars = (q - free) * PRICE
    await state.update_data(quantity=q, free_used=free, stars=stars)
    if stars == 0:
        await db_exec("UPDATE users SET credits=credits-? WHERE user_id=?", (free, message.from_user.id))
        await state.set_state(OrderForm.description)
        await state.update_data(order_id=await create_order(message.from_user.id, q, free, 0))
        await message.answer("Бесплатные задания применены. Кратко опиши, что нужно сделать:")
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"Оплатить {stars} ⭐", callback_data="pay")],
            [InlineKeyboardButton(text="Отмена", callback_data="cancel")]
        ])
        await message.answer(
            f"Заказ: {q} заданий\nБесплатно: {free}\nК оплате: {stars} ⭐",
            reply_markup=kb
        )


async def create_order(uid, q, free, stars):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(
            "INSERT INTO orders(user_id,quantity,free_used,stars_paid,created_at) VALUES(?,?,?,?,?)",
            (uid, q, free, stars, datetime.now(timezone.utc).isoformat())
        )
        await db.commit()
        return cur.lastrowid


@dp.callback_query(F.data == "pay")
async def pay(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    stars = data.get("stars", 0)
    if not stars:
        await call.answer("Сначала создай заказ.", show_alert=True)
        return
    await bot.send_invoice(
        call.from_user.id,
        title="Заказ заданий",
        description=f"Оплата за {data['quantity'] - data['free_used']} заданий",
        payload=f"order:{call.from_user.id}:{data['quantity']}:{data['free_used']}",
        currency="XTR",
        prices=[LabeledPrice(label="Задания", amount=stars)]
    )
    await call.answer()


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def paid(message: Message, state: FSMContext):
    sp = message.successful_payment
    payload = sp.invoice_payload.split(":")
    if len(payload) != 4 or payload[0] != "order" or int(payload[1]) != message.from_user.id:
        await message.answer("Не удалось сопоставить платёж. Напиши администратору.")
        return
    _, uid, q, free = payload
    q, free = int(q), int(free)
    await db_exec(
        "UPDATE users SET credits=MAX(0,credits-?), spent=spent+? WHERE user_id=?",
        (free, sp.total_amount, message.from_user.id)
    )
    oid = await create_order(message.from_user.id, q, free, sp.total_amount)
    await state.update_data(order_id=oid)
    await state.set_state(OrderForm.description)
    await message.answer(f"Оплата прошла! Заказ №{oid}. Кратко опиши, что нужно сделать:")


@dp.message(OrderForm.description)
async def order_description(message: Message, state: FSMContext):
    description = (message.text or "").strip()
    if not description:
        await message.answer("Отправь описание текстом.")
        return
    if len(description) > 2500:
        await message.answer("Слишком длинное описание. Максимум 2500 символов.")
        return
    data = await state.get_data()
    oid = data.get("order_id")
    await db_exec(
        "UPDATE orders SET description=?, status='В обработке' WHERE id=? AND user_id=?",
        (description, oid, message.from_user.id)
    )
    row = await db_one(
        "SELECT quantity,free_used,stars_paid FROM orders WHERE id=?", (oid,)
    )
    await db_exec(
        "UPDATE users SET orders_count=orders_count+1 WHERE user_id=?",
        (message.from_user.id,)
    )
    user_label = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
    await bot.send_message(
        ADMIN_ID,
        f"🆕 <b>Новый заказ №{oid}</b>\n"
        f"Пользователь: {esc(user_label)} (ID <code>{message.from_user.id}</code>)\n"
        f"Заданий: {row[0]}\nБесплатных: {row[1]}\nОплачено: {row[2]} ⭐\n\n"
        f"Описание: {esc(description)}"
    )
    await message.answer(f"Заказ №{oid} отправлен администратору. Статус: «В обработке».")
    await state.clear()
    await main_menu(message)


@dp.callback_query(F.data == "profile")
async def profile(call: CallbackQuery):
    row = await db_one(
        "SELECT credits,spent,orders_count FROM users WHERE user_id=?",
        (call.from_user.id,)
    )
    refs = await db_one(
        "SELECT COUNT(*) FROM referrals WHERE referrer_id=?", (call.from_user.id,)
    )
    credits, spent, orders = row or (0, 0, 0)
    await call.message.edit_text(
        f"👤 <b>Профиль</b>\nБесплатных заданий: {credits}\n"
        f"Потрачено: {spent} ⭐\nЗаказов: {orders}\nПриглашено: {refs[0]}",
        reply_markup=back_kb()
    )
    await call.answer()


@dp.callback_query(F.data == "history")
async def history(call: CallbackQuery):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(
            "SELECT id,quantity,stars_paid,status FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (call.from_user.id,)
        )
        items = await cur.fetchall()
    if not items:
        text = "История заказов пока пуста."
    else:
        text = "<b>Последние заказы:</b>\n" + "\n".join(
            f"№{r[0]} — {r[1]} заданий, {r[2]} ⭐ — {esc(r[3])}" for r in items
        )
    await call.message.edit_text(text, reply_markup=back_kb())
    await call.answer()


@dp.callback_query(F.data == "ref")
async def ref_link(call: CallbackQuery):
    me = await bot.get_me()
    count = await db_one(
        "SELECT COUNT(*) FROM referrals WHERE referrer_id=?", (call.from_user.id,)
    )
    await call.message.edit_text(
        f"🔗 Твоя ссылка:\nhttps://t.me/{me.username}?start=ref_{call.from_user.id}\n\n"
        "За каждого приглашённого — 1 бесплатное задание.\n"
        f"Приглашено: {count[0]}",
        reply_markup=back_kb()
    )
    await call.answer()


def back_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")]
    ])


@dp.callback_query(F.data == "menu")
async def menu(call: CallbackQuery):
    await main_menu(call)
    await call.answer()


@dp.callback_query(F.data == "cancel")
async def cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("Заказ отменён.")
    await call.answer()


@dp.message(Command("admin"))
async def admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("Нет доступа.")
        return
    total = await db_one("SELECT COUNT(*) FROM orders")
    users = await db_one("SELECT COUNT(*) FROM users")
    await message.answer(
        f"⚙️ <b>Админ-панель</b>\nПользователей: {users[0]}\nЗаказов: {total[0]}\n\n"
        "Для ответа на обращение используй /reply ID текст."
    )


async def main():
    if not TOKEN:
        raise RuntimeError("Укажи BOT_TOKEN в переменных окружения.")
    await init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
