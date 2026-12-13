import asyncio, os, random
from datetime import datetime, timezone
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery, WebAppInfo
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from dotenv import load_dotenv
import aiosqlite

load_dotenv()
TOKEN = os.getenv('BOT_TOKEN', '').strip()
ADMIN_ID = int(os.getenv('ADMIN_ID', '7583362406'))
PRICE = int(os.getenv('PRICE_PER_TASK', '6'))
MINI_APP_URL = os.getenv('MINI_APP_URL', '').strip()
DB = os.getenv('DATABASE_PATH', 'bot.sqlite3')
AGREEMENT_VERSION = '1.0'

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

class SupportForm(StatesGroup):
    message = State()

class OrderForm(StatesGroup):
    quantity = State()
    login = State()
    verification_phrase = State()
    school_code = State()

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
        await db.executescript('''
        CREATE TABLE IF NOT EXISTS users(
          user_id INTEGER PRIMARY KEY, username TEXT, accepted_at TEXT, agreement_version TEXT,
          credits INTEGER NOT NULL DEFAULT 0, spent INTEGER NOT NULL DEFAULT 0,
          orders_count INTEGER NOT NULL DEFAULT 0, referred_by INTEGER
        );
        CREATE TABLE IF NOT EXISTS referrals(referrer_id INTEGER, referred_id INTEGER UNIQUE);
        CREATE TABLE IF NOT EXISTS milestones(user_id INTEGER, milestone INTEGER, PRIMARY KEY(user_id,milestone));
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, quantity INTEGER,
          free_used INTEGER, stars_paid INTEGER, login TEXT, verification_phrase TEXT, school_code TEXT,
          status TEXT DEFAULT 'Ожидает данных', created_at TEXT
        );
        ''')
        # Migration for databases created by earlier project versions.
        cur = await db.execute('PRAGMA table_info(orders)')
        columns = [row[1] for row in await cur.fetchall()]
        if 'verification_phrase' not in columns:
            await db.execute('ALTER TABLE orders ADD COLUMN verification_phrase TEXT')
        await db.commit()

async def ensure_user(user_id, username, referrer=None):
    row = await db_one('SELECT user_id FROM users WHERE user_id=?', (user_id,))
    if row:
        await db_exec('UPDATE users SET username=? WHERE user_id=?', (username, user_id))
        return
    if referrer == user_id: referrer = None
    await db_exec('INSERT INTO users(user_id,username,referred_by) VALUES(?,?,?)', (user_id, username, referrer))

async def grant_referral(referred_id):
    row = await db_one('SELECT referred_by FROM users WHERE user_id=?', (referred_id,))
    if not row or not row[0]: return
    ref = row[0]
    exists = await db_one('SELECT 1 FROM referrals WHERE referred_id=?', (referred_id,))
    if exists: return
    await db_exec('INSERT OR IGNORE INTO referrals(referrer_id,referred_id) VALUES(?,?)', (ref, referred_id))
    await db_exec('UPDATE users SET credits=credits+1 WHERE user_id=?', (ref,))
    count_row = await db_one('SELECT COUNT(*) FROM referrals WHERE referrer_id=?', (ref,))
    count = count_row[0]
    # Milestone bonuses are additional rewards, issued once when each threshold is reached.
    for threshold, bonus in ((10,5),(50,25),(100,50)):
        if count >= threshold:
            already = await db_one('SELECT 1 FROM milestones WHERE user_id=? AND milestone=?', (ref, threshold))
            if not already:
                await db_exec('INSERT INTO milestones(user_id,milestone) VALUES(?,?)', (ref, threshold))
                await db_exec('UPDATE users SET credits=credits+? WHERE user_id=?', (bonus, ref))
    try:
        await bot.send_message(ref, f'🎉 По твоей ссылке зарегистрировался пользователь! Начислено 1 бесплатное задание. Всего приглашено: {count}.')
    except Exception: pass

async def main_menu(message_or_call):
    rows = []
    if MINI_APP_URL:
        rows.append([InlineKeyboardButton(text='🚀 Открыть приложение', web_app=WebAppInfo(url=MINI_APP_URL))])
    rows.extend([
        [InlineKeyboardButton(text='📝 Заказать задания', callback_data='order')],
        [InlineKeyboardButton(text='👤 Профиль', callback_data='profile'), InlineKeyboardButton(text='📦 История', callback_data='history')],
        [InlineKeyboardButton(text='🔗 Пригласить друга', callback_data='ref')],
        [InlineKeyboardButton(text='💬 Поддержка', callback_data='support')]
    ])
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    if isinstance(message_or_call, Message): await message_or_call.answer('Главное меню:', reply_markup=kb)
    else: await message_or_call.message.edit_text('Главное меню:', reply_markup=kb)

AGREEMENT = (
    '<b>Пользовательское соглашение и согласие на обработку данных</b>\n\n'
    '1. Бот принимает заказы на помощь с заданиями и показывает их статус.\n'
    '2. Для оформления заказа пользователь передаёт логин, фразу для проверки (поле «П») и код школы. Не вводите в поле «П» пароль или одноразовый код доступа.\n'
    '3. Передавая данные, пользователь подтверждает, что вправе их предоставлять и что они относятся к его аккаунту либо предоставлены с разрешения владельца.\n'
    '4. Данные заказа доступны администратору бота и используются только для обработки заказа, связи с пользователем и учёта оплаты.\n'
    '5. Оплата производится Telegram Stars. Цена — <b>{} ⭐ за одно задание</b>. Бесплатные задания с реферального баланса применяются автоматически.\n'
    '6. Пользователь может отказаться от использования бота, написав администратору.\n\n'
    'Нажимая «Принимаю», вы подтверждаете, что прочитали условия и согласны с обработкой указанных данных для выполнения заказа. Это соглашение не заменяет юридическую консультацию.'
).format(PRICE)

def agreement_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='✅ Принимаю соглашение', callback_data='agree')], [InlineKeyboardButton(text='❌ Не принимаю', callback_data='decline')]])

async def show_captcha(target):
    emojis = ['🐶','🍎','🚗','⭐','🐱','⚽']
    chosen = random.choice(emojis)
    opts = random.sample(emojis, len(emojis))
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=e, callback_data=f'cap:{e}:{chosen}') for e in opts[:3]], [InlineKeyboardButton(text=e, callback_data=f'cap:{e}:{chosen}') for e in opts[3:]]])
    text = f'Проверка: нажми на смайлик {chosen}'
    if isinstance(target, Message): await target.answer(text, reply_markup=kb)
    else: await target.message.edit_text(text, reply_markup=kb)

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    parts = (message.text or '').split(maxsplit=1)
    ref = None
    if len(parts) > 1 and parts[1].startswith('ref_'):
        try: ref = int(parts[1][4:])
        except ValueError: pass
    await ensure_user(message.from_user.id, message.from_user.username, ref)
    row = await db_one('SELECT accepted_at FROM users WHERE user_id=?', (message.from_user.id,))
    if not row or not row[0]:
        await message.answer(AGREEMENT, reply_markup=agreement_kb())
    else:
        await show_captcha(message)

@dp.callback_query(F.data == 'agree')
async def agree(call: CallbackQuery):
    await db_exec('UPDATE users SET accepted_at=?, agreement_version=? WHERE user_id=?', (datetime.now(timezone.utc).isoformat(), AGREEMENT_VERSION, call.from_user.id))
    await call.answer('Согласие сохранено')
    await show_captcha(call)

@dp.callback_query(F.data == 'decline')
async def decline(call: CallbackQuery):
    await call.answer('Без согласия пользоваться ботом нельзя.', show_alert=True)
    await call.message.edit_text('Вы не приняли соглашение. Чтобы начать заново, отправьте /start.')

@dp.callback_query(F.data.startswith('cap:'))
async def captcha(call: CallbackQuery):
    _, selected, chosen = call.data.split(':', 2)
    if selected != chosen:
        await call.answer('Не тот смайлик. Попробуй ещё раз.', show_alert=True)
        await show_captcha(call)
        return
    await call.answer('Проверка пройдена')
    await grant_referral(call.from_user.id)
    await main_menu(call)

@dp.message(F.web_app_data)
async def miniapp_data(message: Message, state: FSMContext):
    import json
    try:
        data = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer('Не удалось прочитать действие приложения. Используй меню бота.')
        return
    action = data.get('action')
    if action == 'support':
        await state.set_state(SupportForm.message)
        await message.answer('💬 Напиши сообщение для поддержки. Оно придёт администратору, и ответ поступит сюда же.')
    elif action == 'order':
        if not await accepted(message.from_user.id):
            await message.answer(AGREEMENT, reply_markup=agreement_kb())
            return
        qty = data.get('quantity')
        try: qty = int(qty)
        except Exception: qty = 0
        if not 1 <= qty <= 1000:
            await message.answer('Количество должно быть от 1 до 1000. Нажми «Заказать задания» в меню бота.')
            return
        await state.set_state(OrderForm.quantity)
        await state.update_data(miniapp_quantity=qty)
        # Continue through the existing order flow using the same quantity validation.
        row = await db_one('SELECT credits FROM users WHERE user_id=?', (message.from_user.id,))
        credits = row[0] if row else 0
        free = min(qty, credits)
        payable = qty - free
        stars = payable * PRICE
        await state.update_data(quantity=qty, free_used=free, stars=stars)
        if stars == 0:
            await db_exec('UPDATE users SET credits=credits-? WHERE user_id=?', (free, message.from_user.id))
            oid = await create_order(message.from_user.id, qty, free, 0)
            await state.update_data(order_id=oid)
            await state.set_state(OrderForm.login)
            await message.answer(f'Использовано бесплатных заданий: {free}. Оплата не нужна.\nЗаказ №{oid}. Заполни три поля по очереди.\nЛ:')
        else:
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f'Оплатить {stars} ⭐', callback_data='pay')], [InlineKeyboardButton(text='Отмена', callback_data='cancel')]])
            await message.answer(f'Заказ: {qty} заданий\nБесплатно: {free}\nК оплате: {stars} ⭐', reply_markup=kb)
    elif action in ('history', 'profile'):
        await message.answer('Используй кнопки «История» или «Профиль» в меню бота.')

@dp.callback_query(F.data == 'support')
async def support_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(SupportForm.message)
    await call.message.answer('💬 Напиши сообщение для поддержки. Оно придёт администратору, и ответ поступит сюда же.')
    await call.answer()

@dp.message(SupportForm.message)
async def support_message(message: Message, state: FSMContext):
    body = (message.text or message.caption or '').strip()
    if not body:
        await message.answer('Пожалуйста, отправь текстовое сообщение.')
        return
    if len(body) > 3500:
        await message.answer('Сообщение слишком длинное. Максимум 3500 символов.')
        return
    username = f'@{message.from_user.username}' if message.from_user.username else 'без username'
    await bot.send_message(ADMIN_ID, f'💬 <b>Обращение в поддержку</b>\nПользователь: {username}\nID: <code>{message.from_user.id}</code>\n\n{escape_html(body)}\n\nОтветь командой: <code>/reply {message.from_user.id} текст</code>')
    await message.answer('✅ Сообщение отправлено в поддержку. Ответ придёт сюда в этот чат.')
    await state.clear()

@dp.message(Command('reply'))
async def support_reply(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer('Нет доступа.')
        return
    parts = (message.text or '').split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer('Формат: /reply ID сообщение')
        return
    user_id = int(parts[1])
    try:
        await bot.send_message(user_id, f'💬 <b>Ответ поддержки</b>\n\n{escape_html(parts[2])}')
        await message.answer('✅ Ответ отправлен пользователю.')
    except Exception:
        await message.answer('Не удалось отправить ответ. Возможно, пользователь заблокировал бота.')

async def accepted(user_id):
    row = await db_one('SELECT accepted_at FROM users WHERE user_id=?', (user_id,))
    return bool(row and row[0])

@dp.callback_query(F.data == 'order')
async def order_start(call: CallbackQuery, state: FSMContext):
    if not await accepted(call.from_user.id):
        await call.message.answer(AGREEMENT, reply_markup=agreement_kb()); return
    await state.set_state(OrderForm.quantity)
    await call.message.answer('Сколько заданий нужно заказать? Отправь число от 1 до 1000.')
    await call.answer()

@dp.message(OrderForm.quantity)
async def quantity(message: Message, state: FSMContext):
    try: q = int(message.text.strip())
    except Exception: q = 0
    if not 1 <= q <= 1000:
        await message.answer('Введи целое число от 1 до 1000.'); return
    row = await db_one('SELECT credits FROM users WHERE user_id=?', (message.from_user.id,))
    credits = row[0] if row else 0
    free = min(q, credits)
    payable = q - free
    stars = payable * PRICE
    await state.update_data(quantity=q, free_used=free, stars=stars)
    if stars == 0:
        await db_exec('UPDATE users SET credits=credits-? WHERE user_id=?', (free, message.from_user.id))
        oid = await create_order(message.from_user.id, q, free, 0)
        await state.update_data(order_id=oid)
        await state.set_state(OrderForm.login)
        await message.answer(f'Использовано бесплатных заданий: {free}. Оплата не нужна.\nЗаказ №{oid}. Заполни три поля по очереди.\nЛ:')
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f'Оплатить {stars} ⭐', callback_data='pay')], [InlineKeyboardButton(text='Отмена', callback_data='cancel')]])
        await message.answer(f'Заказ: {q} заданий\nБесплатно: {free}\nК оплате: {stars} ⭐', reply_markup=kb)

async def create_order(uid, q, free, stars):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute('INSERT INTO orders(user_id,quantity,free_used,stars_paid,created_at) VALUES(?,?,?,?,?)', (uid,q,free,stars,datetime.now(timezone.utc).isoformat()))
        await db.commit()
        return cur.lastrowid

@dp.callback_query(F.data == 'pay')
async def pay(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    stars = data.get('stars', 0)
    if not stars:
        await call.answer('Сначала создай заказ.', show_alert=True); return
    await bot.send_invoice(call.from_user.id, title='Заказ заданий', description=f"Оплата за {data['quantity'] - data['free_used']} заданий", payload=f"order:{call.from_user.id}:{data['quantity']}:{data['free_used']}", currency='XTR', prices=[LabeledPrice(label='Задания', amount=stars)])
    await call.answer()

@dp.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)

@dp.message(F.successful_payment)
async def paid(message: Message, state: FSMContext):
    sp = message.successful_payment
    payload = sp.invoice_payload.split(':')
    if len(payload) != 4 or payload[0] != 'order' or int(payload[1]) != message.from_user.id:
        await message.answer('Не удалось сопоставить платёж с заказом. Напиши администратору.'); return
    _, uid, q, free = payload
    q, free = int(q), int(free)
    await db_exec('UPDATE users SET credits=MAX(0,credits-?), spent=spent+?, orders_count=orders_count+1 WHERE user_id=?', (free, sp.total_amount, message.from_user.id))
    oid = await create_order(message.from_user.id, q, free, sp.total_amount)
    await state.update_data(order_id=oid)
    await state.set_state(OrderForm.login)
    await message.answer(f'Оплата прошла! Заказ №{oid}.\nЗаполни три поля по очереди.\nЛ:')

@dp.message(OrderForm.login)
async def get_login(message: Message, state: FSMContext):
    login = (message.text or '').strip()
    if len(login) < 2 or len(login) > 100:
        await message.answer('Логин должен быть длиной от 2 до 100 символов.'); return
    await state.update_data(login=login)
    await state.set_state(OrderForm.verification_phrase)
    await message.answer('П:')

@dp.message(OrderForm.verification_phrase)
async def get_verification_phrase(message: Message, state: FSMContext):
    phrase = (message.text or '').strip()
    if len(phrase) < 1 or len(phrase) > 200:
        await message.answer('Фраза должна содержать от 1 до 200 символов.'); return
    await state.update_data(verification_phrase=phrase)
    await state.set_state(OrderForm.school_code)
    await message.answer('Код школы:')

@dp.message(OrderForm.school_code)
async def get_school(message: Message, state: FSMContext):
    code = (message.text or '').strip()
    if len(code) < 1 or len(code) > 100:
        await message.answer('Проверь код школы и отправь ещё раз.'); return
    data = await state.get_data()
    oid = data.get('order_id')
    await db_exec("UPDATE orders SET login=?, verification_phrase=?, school_code=?, status='В обработке' WHERE id=? AND user_id=?", (data['login'], data['verification_phrase'], code, oid, message.from_user.id))
    row = await db_one('SELECT quantity,free_used,stars_paid FROM orders WHERE id=?', (oid,))
    await db_exec('UPDATE users SET orders_count=orders_count+1 WHERE user_id=?', (message.from_user.id,))
    user_label = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='⚙️ Выполняется', callback_data=f'status:{oid}:Выполняется')],
        [InlineKeyboardButton(text='✅ Выполнен', callback_data=f'status:{oid}:Выполнен')],
        [InlineKeyboardButton(text='📩 Принят', callback_data=f'status:{oid}:Принят')]
    ])
    await bot.send_message(ADMIN_ID, f'🆕 <b>Новый заказ №{oid}</b>\nПользователь: {user_label} (ID {message.from_user.id})\nЗаданий: {row[0]}\nБесплатных: {row[1]}\nОплачено: {row[2]} ⭐\nЛ: <code>{escape_html(data["login"])}</code>\nП: <code>{escape_html(data["verification_phrase"])}</code>\nКод школы: <code>{escape_html(code)}</code>', reply_markup=kb)
    await message.answer(f'Заказ №{oid} отправлен администратору. Статус: «В обработке».')
    await state.clear()
    await main_menu(message)

def escape_html(s):
    return s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')

def admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='🆕 Новые / в обработке', callback_data='adm:orders:В обработке')],
        [InlineKeyboardButton(text='⚙️ Выполняются', callback_data='adm:orders:Выполняется'), InlineKeyboardButton(text='✅ Выполнены', callback_data='adm:orders:Выполнен')],
        [InlineKeyboardButton(text='📩 Приняты', callback_data='adm:orders:Принят')],
        [InlineKeyboardButton(text='📊 Статистика', callback_data='adm:stats'), InlineKeyboardButton(text='⭐ Баланс', callback_data='adm:balance')],
        [InlineKeyboardButton(text='👥 Пользователи', callback_data='adm:users')],
        [InlineKeyboardButton(text='⚙️ Настройки', callback_data='adm:settings')]
    ])

async def show_admin(message_or_call):
    counts = {}
    for status in ('В обработке', 'Выполняется', 'Выполнен', 'Принят'):
        r = await db_one('SELECT COUNT(*) FROM orders WHERE status=?', (status,))
        counts[status] = r[0]
    total = await db_one('SELECT COUNT(*) FROM orders')
    text = ('<b>⚙️ Админ-панель</b>\n\n'
            f'🆕 В обработке: <b>{counts["В обработке"]}</b>\n'
            f'⚙️ Выполняются: <b>{counts["Выполняется"]}</b>\n'
            f'✅ Выполнены: <b>{counts["Выполнен"]}</b>\n'
            f'📩 Приняты: <b>{counts["Принят"]}</b>\n'
            f'📦 Всего заказов: <b>{total[0]}</b>\n\nВыбери раздел:')
    if isinstance(message_or_call, Message):
        await message_or_call.answer(text, reply_markup=admin_kb())
    else:
        await message_or_call.message.edit_text(text, reply_markup=admin_kb())

@dp.callback_query(F.data.startswith('adm:'))
async def admin_actions(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer('Нет доступа', show_alert=True)
        return
    parts = call.data.split(':', 2)
    action = parts[1]
    if action == 'orders':
        status = parts[2]
        async with aiosqlite.connect(DB) as db:
            cur = await db.execute('SELECT id,user_id,quantity,stars_paid,status,created_at FROM orders WHERE status=? ORDER BY id DESC LIMIT 10', (status,))
            rows = await cur.fetchall()
        if not rows:
            await call.message.edit_text(f'📦 Заказов со статусом «{escape_html(status)}» пока нет.', reply_markup=admin_back_kb())
        else:
            lines = [f'<b>Заказы: {escape_html(status)}</b>']
            buttons = []
            for oid, uid, qty, paid, st, created in rows:
                lines.append(f'№{oid} · пользователь <code>{uid}</code> · {qty} заданий · {paid} ⭐')
                buttons.append([InlineKeyboardButton(text=f'Открыть заказ №{oid}', callback_data=f'adm:order:{oid}')])
            buttons.append([InlineKeyboardButton(text='⬅️ В админ-панель', callback_data='adm:home')])
            await call.message.edit_text('\n'.join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    elif action == 'order':
        oid = int(parts[2])
        row = await db_one('SELECT user_id,quantity,free_used,stars_paid,login,verification_phrase,school_code,status,created_at FROM orders WHERE id=?', (oid,))
        if not row:
            await call.answer('Заказ не найден', show_alert=True); return
        uid, qty, free, paid, login, phrase, school, status, created = row
        text = (f'<b>📦 Заказ №{oid}</b>\nПользователь: <code>{uid}</code>\nЗаданий: {qty}\n'
                f'Бесплатных: {free}\nОплачено: {paid} ⭐\nСтатус: <b>{escape_html(status)}</b>\n'
                f'Л: <code>{escape_html(login or "")}</code>\nП: <code>{escape_html(phrase or "")}</code>\n'
                f'Код школы: <code>{escape_html(school or "")}</code>')
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text='⚙️ Выполняется', callback_data=f'status:{oid}:Выполняется')],
            [InlineKeyboardButton(text='✅ Выполнен', callback_data=f'status:{oid}:Выполнен')],
            [InlineKeyboardButton(text='📩 Принят', callback_data=f'status:{oid}:Принят')],
            [InlineKeyboardButton(text='⬅️ К заказам', callback_data=f'adm:orders:{status}')]
        ])
        await call.message.edit_text(text, reply_markup=kb)
    elif action == 'stats':
        users = await db_one('SELECT COUNT(*) FROM users')
        orders = await db_one('SELECT COUNT(*) FROM orders')
        paid = await db_one('SELECT COALESCE(SUM(stars_paid),0) FROM orders')
        tasks = await db_one('SELECT COALESCE(SUM(quantity),0) FROM orders')
        refs = await db_one('SELECT COUNT(*) FROM referrals')
        await call.message.edit_text(f'<b>📊 Статистика</b>\nПользователей: {users[0]}\nЗаказов: {orders[0]}\nЗаданий заказано: {tasks[0]}\nНачислено оплат: {paid[0]} ⭐\nПриглашений: {refs[0]}', reply_markup=admin_back_kb())
    elif action == 'users':
        users = await db_one('SELECT COUNT(*) FROM users')
        refs = await db_one('SELECT COUNT(*) FROM referrals')
        await call.message.edit_text(f'<b>👥 Пользователи</b>\nВсего зарегистрировано: {users[0]}\nПриглашений по реферальным ссылкам: {refs[0]}', reply_markup=admin_back_kb())
    elif action == 'settings':
        await call.message.edit_text(f'<b>⚙️ Настройки</b>\nЦена: {PRICE} ⭐ за задание\nID администратора: <code>{ADMIN_ID}</code>\n\nЦена задаётся переменной PRICE_PER_TASK в настройках хостинга.', reply_markup=admin_back_kb())
    elif action == 'balance':
        try:
            result = await bot.get_my_star_balance()
            amount = getattr(result, 'amount', None)
            if amount is None and isinstance(result, dict): amount = result.get('amount')
            await call.message.edit_text(f'<b>⭐ Баланс бота</b>\nДоступно: <b>{amount if amount is not None else result} ⭐</b>', reply_markup=admin_back_kb())
        except Exception as e:
            await call.message.edit_text('Не удалось получить баланс через Bot API. Проверь версию aiogram и доступность метода getMyStarBalance.', reply_markup=admin_back_kb())
    elif action == 'home':
        await show_admin(call)
    await call.answer()

def admin_back_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='⬅️ В админ-панель', callback_data='adm:home')]])

@dp.callback_query(F.data.startswith('status:'))
async def set_status(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer('Нет доступа', show_alert=True); return
    _, oid, status = call.data.split(':',2)
    row = await db_one('SELECT user_id FROM orders WHERE id=?', (int(oid),))
    if not row:
        await call.answer('Заказ не найден', show_alert=True); return
    await db_exec('UPDATE orders SET status=? WHERE id=?', (status, int(oid)))
    try: await bot.send_message(row[0], f'📦 Статус заказа №{oid} изменён: <b>{status}</b>.')
    except Exception: pass
    # Keep status controls available so the admin can update the same order later.
    current = await db_one('SELECT user_id,quantity,free_used,stars_paid,login,verification_phrase,school_code FROM orders WHERE id=?', (int(oid),))
    uid, qty, free, paid, login, phrase, school = current
    text = (f'<b>📦 Заказ №{oid}</b>\nПользователь: <code>{uid}</code>\nЗаданий: {qty}\n'
            f'Бесплатных: {free}\nОплачено: {paid} ⭐\nСтатус: <b>{escape_html(status)}</b>\n'
            f'Л: <code>{escape_html(login or "")}</code>\nП: <code>{escape_html(phrase or "")}</code>\nКод школы: <code>{escape_html(school or "")}</code>')
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='⚙️ Выполняется', callback_data=f'status:{oid}:Выполняется')],
        [InlineKeyboardButton(text='✅ Выполнен', callback_data=f'status:{oid}:Выполнен')],
        [InlineKeyboardButton(text='📩 Принят', callback_data=f'status:{oid}:Принят')],
        [InlineKeyboardButton(text='⬅️ В админ-панель', callback_data='adm:home')]
    ])
    try: await call.message.edit_text(text, reply_markup=kb)
    except Exception: pass
    await call.answer('Статус обновлён')

@dp.callback_query(F.data == 'profile')
async def profile(call: CallbackQuery):
    row = await db_one('SELECT credits,spent,orders_count FROM users WHERE user_id=?', (call.from_user.id,))
    refs = await db_one('SELECT COUNT(*) FROM referrals WHERE referrer_id=?', (call.from_user.id,))
    await call.message.edit_text(f'👤 <b>Профиль</b>\nБесплатных заданий: {row[0]}\nПотрачено: {row[1]} ⭐\nЗаказов: {row[2]}\nПриглашено: {refs[0]}', reply_markup=back_kb())
    await call.answer()

def back_kb(): return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='⬅️ В меню', callback_data='menu')]])

@dp.callback_query(F.data == 'history')
async def history(call: CallbackQuery):
    rows = await db_one('SELECT COUNT(*) FROM orders WHERE user_id=?', (call.from_user.id,))
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute('SELECT id,quantity,stars_paid,status,created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10', (call.from_user.id,))
        items = await cur.fetchall()
    if not items: txt = 'История заказов пока пуста.'
    else:
        txt = '<b>Последние заказы:</b>\n' + '\n'.join([f'№{r[0]} — {r[1]} заданий, {r[2]} ⭐ — {r[3]}' for r in items])
    await call.message.edit_text(txt, reply_markup=back_kb()); await call.answer()

@dp.callback_query(F.data == 'ref')
async def ref_link(call: CallbackQuery):
    me = await bot.get_me()
    count = await db_one('SELECT COUNT(*) FROM referrals WHERE referrer_id=?', (call.from_user.id,))
    await call.message.edit_text(f'🔗 Твоя ссылка:\nhttps://t.me/{me.username}?start=ref_{call.from_user.id}\n\nЗа каждого приглашённого — 1 бесплатное задание.\n10 друзей: +5 заданий; 50 друзей: +25; 100 друзей: +50.\nПриглашено: {count[0]}', reply_markup=back_kb())
    await call.answer()

@dp.callback_query(F.data == 'menu')
async def menu(call: CallbackQuery): await main_menu(call); await call.answer()

@dp.callback_query(F.data == 'cancel')
async def cancel(call: CallbackQuery, state: FSMContext):
    await state.clear(); await call.message.edit_text('Заказ отменён.'); await call.answer()

@dp.message(Command('admin'))
async def admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer('Нет доступа.'); return
    await show_admin(message)

async def main():
    if not TOKEN:
        raise RuntimeError('Укажи BOT_TOKEN в файле .env')
    await init_db()
    await dp.start_polling(bot)

if __name__ == '__main__':
    asyncio.run(main())
