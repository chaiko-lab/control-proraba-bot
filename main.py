
import asyncio
import html
import logging
import os
import secrets
from collections import defaultdict
from datetime import date, datetime, timedelta

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InputMediaPhoto,
    InputMediaVideo,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.deep_linking import create_start_link
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")

router = Router()
db_pool: asyncpg.Pool | None = None
bot: Bot | None = None

ROLE_OWNER = "owner"
ROLE_FOREMAN = "foreman"

CATEGORIES = [
    "🧱 Материалы",
    "👷 Работа / бригада",
    "🚚 Доставка",
    "🛠 Инструмент и аренда",
    "📄 Документы и услуги",
    "🧾 Прочее",
]

STATUSES = [
    "📝 Планируется",
    "🔨 В работе",
    "⏸ Приостановлен",
    "✅ Завершён",
    "❌ Отменён",
]

MATERIALS_OPTIONS = [
    "✅ Материалы включены в договор",
    "❌ Материалы оплачиваются отдельно",
]

active_company: dict[int, int] = {}
report_selection: dict[int, set[int]] = {}
album_buffers: dict[tuple[int, str], list[dict]] = defaultdict(list)
album_tasks: dict[tuple[int, str], asyncio.Task] = {}
pending_media: dict[int, list[dict]] = {}


class CreateCompany(StatesGroup):
    name = State()


class AddObject(StatesGroup):
    name = State()
    contract_amount = State()
    materials = State()
    markup = State()
    extra_fields = State()
    advance = State()
    start_date = State()
    deadline = State()
    status = State()


class AddExpense(StatesGroup):
    object_id = State()
    amount = State()
    category = State()
    note = State()


class EditObject(StatesGroup):
    object_id = State()
    field = State()
    value = State()
    materials = State()
    markup = State()
    status = State()


class ManageExpense(StatesGroup):
    object_id = State()
    expense_id = State()
    field = State()
    value = State()
    confirm_delete = State()


class AddMedia(StatesGroup):
    object_id = State()
    caption = State()


class ViewMedia(StatesGroup):
    object_id = State()


async def init_db():
    global db_pool
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)

    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS companies (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                owner_telegram_id BIGINT NOT NULL,
                invite_code TEXT UNIQUE NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS company_members (
                id SERIAL PRIMARY KEY,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                telegram_id BIGINT NOT NULL,
                name TEXT,
                role TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                UNIQUE (company_id, telegram_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS objects (
                id SERIAL PRIMARY KEY,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                created_by BIGINT NOT NULL,
                name TEXT NOT NULL,
                contract_amount NUMERIC NOT NULL DEFAULT 0,
                materials_included BOOLEAN NOT NULL DEFAULT TRUE,
                materials_markup_percent NUMERIC NOT NULL DEFAULT 0,
                advance_amount NUMERIC NOT NULL DEFAULT 0,
                start_date TEXT,
                deadline TEXT,
                status TEXT NOT NULL DEFAULT '📝 Планируется',
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS object_members (
                id SERIAL PRIMARY KEY,
                object_id INTEGER NOT NULL REFERENCES objects(id),
                telegram_id BIGINT NOT NULL,
                UNIQUE (object_id, telegram_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id SERIAL PRIMARY KEY,
                object_id INTEGER NOT NULL REFERENCES objects(id),
                amount NUMERIC NOT NULL,
                category TEXT NOT NULL,
                note TEXT,
                created_by BIGINT,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS media_groups (
                id SERIAL PRIMARY KEY,
                object_id INTEGER NOT NULL REFERENCES objects(id),
                uploaded_by BIGINT NOT NULL,
                caption TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS media (
                id SERIAL PRIMARY KEY,
                group_id INTEGER,
                telegram_file_id TEXT,
                media_type TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS group_id INTEGER")
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS telegram_file_id TEXT")
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS media_type TEXT")
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS object_id INTEGER")
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS uploaded_by BIGINT")
        await conn.execute("ALTER TABLE media ADD COLUMN IF NOT EXISTS caption TEXT")
        await conn.execute("ALTER TABLE media ALTER COLUMN object_id DROP NOT NULL")
        await conn.execute("ALTER TABLE media ALTER COLUMN uploaded_by DROP NOT NULL")
        await conn.execute("ALTER TABLE media ALTER COLUMN caption DROP NOT NULL")
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_media_groups_object_date
            ON media_groups (object_id, created_at DESC)
        """)


def owner_menu():
    builder = ReplyKeyboardBuilder()
    for text in (
        "➕ Новый объект", "📂 Мои объекты", "💸 Добавить расход", "✏️ Редактировать расход",
        "🗑 Удалить расход", "📊 Отчёт", "🖼 Медиа объекта", "⚙️ Настроить объект",
        "👥 Пригласить прораба", "🏢 Мои компании"
    ):
        builder.button(text=text)
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def foreman_menu():
    builder = ReplyKeyboardBuilder()
    for text in (
        "📂 Мои объекты", "💸 Добавить расход", "✏️ Редактировать расход",
        "🗑 Удалить расход", "📊 Отчёт", "🖼 Медиа объекта",
        "⚙️ Настроить объект", "🏢 Мои компании"
    ):
        builder.button(text=text)
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def menu_for_role(role: str):
    return owner_menu() if role == ROLE_OWNER else foreman_menu()


def cancel_menu():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True)


def skip_menu():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⏭ Пропустить")], [KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def object_menu(objects):
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=f"🏗 {row['name']}")] for row in objects]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def categories_menu():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=item)] for item in CATEGORIES]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def materials_menu():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=item)] for item in MATERIALS_OPTIONS]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def statuses_menu():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=item)] for item in STATUSES]
        + [[KeyboardButton(text="⏭ Пропустить")], [KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def extra_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Заполнить дополнительные данные")],
            [KeyboardButton(text="⏭ Пропустить")],
            [KeyboardButton(text="⬅️ Отмена")],
        ], resize_keyboard=True
    )


def edit_menu(role: str):
    values = ["📌 Изменить статус"]
    if role == ROLE_OWNER:
        values = [
            "📦 Изменить учёт материалов", "📈 Изменить наценку на материалы",
            "💵 Изменить аванс", "📅 Изменить дату старта", "⏰ Изменить дедлайн",
            "📌 Изменить статус", "👥 Управление доступом"
        ]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=item)] for item in values]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def expense_edit_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💰 Изменить сумму"), KeyboardButton(text="📌 Изменить категорию")],
            [KeyboardButton(text="📝 Изменить комментарий"), KeyboardButton(text="🗑 Удалить расход")],
            [KeyboardButton(text="⬅️ Отмена")],
        ], resize_keyboard=True
    )


def expense_delete_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Да, удалить")],
            [KeyboardButton(text="❌ Нет, оставить")],
        ], resize_keyboard=True
    )


def expense_choice_menu(expenses):
    rows = []
    for row in expenses:
        note = str(row["note"] or "без комментария").replace("\n", " ")
        rows.append([
            KeyboardButton(
                text=f"🧾 {row['id']} — {float(row['amount']):,.0f} ₽ — {row['category']} — {note[:32]}"
            )
        ])
    rows.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def parse_amount(value: str, zero_allowed: bool = False) -> float:
    amount = float(value.replace(" ", "").replace(",", "."))
    if zero_allowed and amount >= 0:
        return amount
    if not zero_allowed and amount > 0:
        return amount
    raise ValueError


def parse_percent(value: str) -> float:
    percent = float(value.replace(" ", "").replace(",", ".").replace("%", ""))
    if 0 <= percent <= 100:
        return percent
    raise ValueError


def valid_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%d.%m.%Y")
        return True
    except ValueError:
        return False


def optional(value):
    return value if value else "не указано"


def material_text(included: bool, markup: float):
    return "включены в договор" if included else f"отдельно, наценка {float(markup):g}%"


async def membership(user_id: int, company_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM company_members WHERE telegram_id = $1 AND company_id = $2",
            user_id, company_id
        )


async def companies_for_user(user_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT c.id, c.name, cm.role
            FROM companies c
            JOIN company_members cm ON cm.company_id = c.id
            WHERE cm.telegram_id = $1 ORDER BY c.id
            """, user_id
        )


async def current_company(user_or_callback) -> int | None:
    user_id = user_or_callback.from_user.id
    if user_id in active_company:
        return active_company[user_id]
    rows = await companies_for_user(user_id)
    if len(rows) == 1:
        active_company[user_id] = rows[0]["id"]
        return rows[0]["id"]
    return None


async def available_objects(company_id: int, user_id: int, role: str):
    async with db_pool.acquire() as conn:
        if role == ROLE_OWNER:
            return await conn.fetch(
                """
                SELECT id, name, contract_amount, materials_included,
                       materials_markup_percent, advance_amount, start_date,
                       deadline, status
                FROM objects WHERE company_id = $1 ORDER BY id DESC
                """, company_id
            )
        return await conn.fetch(
            """
            SELECT o.id, o.name, o.contract_amount, o.materials_included,
                   o.materials_markup_percent, o.advance_amount, o.start_date,
                   o.deadline, o.status
            FROM objects o JOIN object_members om ON om.object_id = o.id
            WHERE o.company_id = $1 AND om.telegram_id = $2 ORDER BY o.id DESC
            """, company_id, user_id
        )


async def no_company(message: Message):
    await message.answer(
        "У тебя пока нет компании.\n\n"
        "Владелец может создать её командой /create_company, "
        "а прораб должен перейти по ссылке-приглашению."
    )


@router.message(CommandStart(deep_link=True))
async def start_deep_link(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    if not command.args or not command.args.startswith("join_"):
        await start(message, state)
        return
    code = command.args.replace("join_", "", 1)
    async with db_pool.acquire() as conn:
        company = await conn.fetchrow("SELECT id, name FROM companies WHERE invite_code = $1", code)
        if not company:
            await message.answer("Ссылка недействительна. Попроси новую ссылку у директора.")
            return
        await conn.execute(
            """
            INSERT INTO company_members (company_id, telegram_id, name, role)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (company_id, telegram_id) DO NOTHING
            """, company["id"], message.from_user.id, message.from_user.full_name, ROLE_FOREMAN
        )
    active_company[message.from_user.id] = company["id"]
    await message.answer(
        f"✅ Ты присоединился к компании <b>{company['name']}</b> как прораб.\n\n"
        "Директор должен подключить тебя к объектам.",
        parse_mode="HTML", reply_markup=foreman_menu()
    )


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    rows = await companies_for_user(message.from_user.id)
    if not rows:
        await message.answer(
            "Привет! Я «Контроль прораба».\n\n"
            "Владелец: /create_company\n"
            "Прораб: перейди по ссылке-приглашению."
        )
        return
    if len(rows) == 1:
        active_company[message.from_user.id] = rows[0]["id"]
        await message.answer(
            f"Привет! Ты в компании <b>{rows[0]['name']}</b>.",
            parse_mode="HTML", reply_markup=menu_for_role(rows[0]["role"])
        )
        return
    await company_picker(message)


async def company_picker(message: Message):
    rows = await companies_for_user(message.from_user.id)
    builder = InlineKeyboardBuilder()
    for row in rows:
        role = "владелец" if row["role"] == ROLE_OWNER else "прораб"
        builder.button(text=f"🏢 {row['name']} ({role})", callback_data=f"company:{row['id']}")
    builder.adjust(1)
    await message.answer("Выбери компанию:", reply_markup=builder.as_markup())


@router.message(F.text == "🏢 Мои компании", StateFilter(None))
async def my_companies(message: Message):
    await company_picker(message)


@router.callback_query(F.data.startswith("company:"))
async def choose_company(callback: CallbackQuery):
    company_id = int(callback.data.split(":")[1])
    active_company[callback.from_user.id] = company_id
    row = await membership(callback.from_user.id, company_id)
    await callback.message.edit_text("✅ Компания выбрана.")
    await callback.message.answer("Меню обновлено.", reply_markup=menu_for_role(row["role"]))
    await callback.answer()


@router.message(Command("create_company"), StateFilter(None))
async def create_company(message: Message, state: FSMContext):
    await state.set_state(CreateCompany.name)
    await message.answer("Напиши название компании.", reply_markup=cancel_menu())


@router.message(CreateCompany.name)
async def create_company_save(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2:
        await message.answer("Название слишком короткое.")
        return
    code = secrets.token_hex(4)
    async with db_pool.acquire() as conn:
        company_id = await conn.fetchval(
            "INSERT INTO companies (name, owner_telegram_id, invite_code) VALUES ($1, $2, $3) RETURNING id",
            name, message.from_user.id, code
        )
        await conn.execute(
            "INSERT INTO company_members (company_id, telegram_id, name, role) VALUES ($1, $2, $3, $4)",
            company_id, message.from_user.id, message.from_user.full_name, ROLE_OWNER
        )
    active_company[message.from_user.id] = company_id
    await state.clear()
    await message.answer(f"✅ Компания <b>{name}</b> создана.", parse_mode="HTML", reply_markup=owner_menu())


@router.message(F.text == "👥 Пригласить прораба", StateFilter(None))
async def invite(message: Message):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    member = await membership(message.from_user.id, company_id)
    if not member:
        await message.answer("Не удалось определить твою роль в компании.")
        return
    if member["role"] != ROLE_OWNER:
        await message.answer("Приглашать прорабов может только владелец компании.")
        return
    async with db_pool.acquire() as conn:
        company = await conn.fetchrow("SELECT name, invite_code FROM companies WHERE id = $1", company_id)
    if not company:
        await message.answer("Компания не найдена. Выбери её заново через «🏢 Мои компании».")
        return
    try:
        invite_link = await create_start_link(bot, f"join_{company['invite_code']}", encode=False)
        await message.answer(
            "👥 <b>Приглашение для прораба</b>\n\n"
            f"Компания: <b>{html.escape(company['name'])}</b>\n\n"
            f"Отправь прораба по ссылке:\n{invite_link}\n\n"
            "После входа подключи его к объектам через «⚙️ Настроить объект».",
            parse_mode="HTML"
        )
    except Exception:
        logging.exception("Invite link creation failed")
        await message.answer("Не удалось создать ссылку приглашения. Проверь Deploy Logs Railway.")


@router.message(F.text == "⬅️ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    pending_media.pop(message.from_user.id, None)
    company_id = await current_company(message)
    role = ROLE_FOREMAN
    if company_id:
        row = await membership(message.from_user.id, company_id)
        if row:
            role = row["role"]
    await message.answer("Действие отменено.", reply_markup=menu_for_role(role))


@router.message(F.text == "➕ Новый объект", StateFilter(None))
async def add_object_start(message: Message, state: FSMContext):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    if not row or row["role"] != ROLE_OWNER:
        await message.answer("Создавать объект может только владелец.")
        return
    await state.set_state(AddObject.name)
    await message.answer("Шаг 1. Название объекта:", reply_markup=cancel_menu())


@router.message(AddObject.name)
async def add_object_name(message: Message, state: FSMContext):
    value = message.text.strip()
    if len(value) < 2:
        await message.answer("Название слишком короткое.")
        return
    await state.update_data(name=value)
    await state.set_state(AddObject.contract_amount)
    await message.answer("Шаг 2. Сумма договора или сметы:", reply_markup=cancel_menu())


@router.message(AddObject.contract_amount)
async def add_object_amount(message: Message, state: FSMContext):
    try:
        value = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи положительную сумму числом.")
        return
    await state.update_data(contract_amount=value)
    await state.set_state(AddObject.materials)
    await message.answer("Материалы входят в договор?", reply_markup=materials_menu())


@router.message(AddObject.materials)
async def add_object_materials(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери вариант кнопкой.")
        return
    included = message.text == MATERIALS_OPTIONS[0]
    await state.update_data(materials_included=included)
    if included:
        await state.update_data(materials_markup_percent=0)
        await state.set_state(AddObject.extra_fields)
        await message.answer("Заполнить дополнительные поля?", reply_markup=extra_menu())
        return
    await state.set_state(AddObject.markup)
    await message.answer("Наценка на материалы в процентах (0–100):", reply_markup=cancel_menu())


@router.message(AddObject.markup)
async def add_object_markup(message: Message, state: FSMContext):
    try:
        value = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи число от 0 до 100.")
        return
    await state.update_data(materials_markup_percent=value)
    await state.set_state(AddObject.extra_fields)
    await message.answer("Заполнить дополнительные поля?", reply_markup=extra_menu())


@router.message(AddObject.extra_fields)
async def add_object_extra(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await save_object(message, state)
        return
    if message.text != "✅ Заполнить дополнительные данные":
        await message.answer("Выбери кнопку.")
        return
    await state.set_state(AddObject.advance)
    await message.answer("Аванс, включая 0:", reply_markup=skip_menu())


@router.message(AddObject.advance)
async def add_object_advance(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        value = 0
    else:
        try:
            value = parse_amount(message.text, zero_allowed=True)
        except ValueError:
            await message.answer("Введи аванс числом, включая 0.")
            return
    await state.update_data(advance_amount=value)
    await state.set_state(AddObject.start_date)
    await message.answer("Дата старта ДД.ММ.ГГГГ или пропусти:", reply_markup=skip_menu())


@router.message(AddObject.start_date)
async def add_object_start_date(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        value = None
    elif valid_date(message.text.strip()):
        value = message.text.strip()
    else:
        await message.answer("Формат: ДД.ММ.ГГГГ.")
        return
    await state.update_data(start_date=value)
    await state.set_state(AddObject.deadline)
    await message.answer("Дедлайн ДД.ММ.ГГГГ или пропусти:", reply_markup=skip_menu())


@router.message(AddObject.deadline)
async def add_object_deadline(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        value = None
    elif valid_date(message.text.strip()):
        value = message.text.strip()
    else:
        await message.answer("Формат: ДД.ММ.ГГГГ.")
        return
    await state.update_data(deadline=value)
    await state.set_state(AddObject.status)
    await message.answer("Статус объекта или пропусти:", reply_markup=statuses_menu())


@router.message(AddObject.status)
async def add_object_status(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        value = STATUSES[0]
    elif message.text in STATUSES:
        value = message.text
    else:
        await message.answer("Выбери статус кнопкой.")
        return
    await state.update_data(status=value)
    await save_object(message, state)


async def save_object(message: Message, state: FSMContext):
    data = await state.get_data()
    company_id = await current_company(message)
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO objects
            (company_id, created_by, name, contract_amount, materials_included,
             materials_markup_percent, advance_amount, start_date, deadline, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            """,
            company_id, message.from_user.id, data["name"], data["contract_amount"],
            data.get("materials_included", True), data.get("materials_markup_percent", 0),
            data.get("advance_amount", 0), data.get("start_date"), data.get("deadline"),
            data.get("status", STATUSES[0])
        )
    await state.clear()
    await message.answer("✅ Объект добавлен.", reply_markup=owner_menu())


@router.message(F.text == "📂 Мои объекты", StateFilter(None))
async def list_objects(message: Message):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    if not objects:
        await message.answer("Доступных объектов пока нет.")
        return
    text = "📂 <b>Мои объекты</b>\n\n"
    for item in objects:
        text += (
            f"🏗 <b>{item['name']}</b>\n"
            f"💰 Договор: {float(item['contract_amount']):,.0f} ₽\n"
            f"📦 Материалы: {material_text(item['materials_included'], item['materials_markup_percent'])}\n"
            f"💵 Аванс: {float(item['advance_amount']):,.0f} ₽\n"
            f"📅 Старт: {optional(item['start_date'])}\n"
            f"⏰ Дедлайн: {optional(item['deadline'])}\n"
            f"📌 Статус: {item['status']}\n\n"
        )
    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "💸 Добавить расход", StateFilter(None))
async def expense_start(message: Message, state: FSMContext):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    if not objects:
        await message.answer("Нет доступных объектов.")
        return
    await state.set_state(AddExpense.object_id)
    await message.answer("Выбери объект:", reply_markup=object_menu(objects))


@router.message(AddExpense.object_id)
async def expense_object(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    company_id = await current_company(message)
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Объект не найден.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(AddExpense.amount)
    await message.answer("Сумма расхода:", reply_markup=cancel_menu())


@router.message(AddExpense.amount)
async def expense_amount(message: Message, state: FSMContext):
    try:
        value = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи положительную сумму.")
        return
    await state.update_data(amount=value)
    await state.set_state(AddExpense.category)
    await message.answer("Категория расхода:", reply_markup=categories_menu())


@router.message(AddExpense.category)
async def expense_category(message: Message, state: FSMContext):
    if message.text not in CATEGORIES:
        await message.answer("Выбери категорию кнопкой.")
        return
    await state.update_data(category=message.text)
    await state.set_state(AddExpense.note)
    await message.answer("На что потратил деньги?", reply_markup=cancel_menu())


@router.message(AddExpense.note)
async def expense_note(message: Message, state: FSMContext):
    note = message.text.strip()
    if len(note) < 2:
        await message.answer("Напиши описание траты.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        expense_id = await conn.fetchval(
            """
            INSERT INTO expenses (object_id, amount, category, note, created_by)
            VALUES ($1, $2, $3, $4, $5) RETURNING id
            """, data["object_id"], data["amount"], data["category"], note, message.from_user.id
        )
        owner_ids = await conn.fetch(
            """
            SELECT cm.telegram_id
            FROM company_members cm
            JOIN objects o ON o.company_id = cm.company_id
            WHERE o.id = $1 AND cm.role = $2 AND cm.telegram_id <> $3
            """, data["object_id"], ROLE_OWNER, message.from_user.id
        )
        object_name = await conn.fetchval("SELECT name FROM objects WHERE id = $1", data["object_id"])
    await notify_owners(
        owner_ids,
        "💸 <b>Новый расход</b>\n\n"
        f"🏗 {object_name}\n"
        f"👷 Добавил: {html.escape(message.from_user.full_name)}\n"
        f"💰 Сумма: {data['amount']:,.0f} ₽\n"
        f"📌 Категория: {data['category']}\n"
        f"📝 {html.escape(note)}"
    )
    await state.clear()
    company_id = await current_company(message)
    row = await membership(message.from_user.id, company_id)
    await message.answer("✅ Расход добавлен.", reply_markup=menu_for_role(row["role"]))


async def notify_owners(owner_rows, text: str):
    for owner_row in owner_rows:
        try:
            await bot.send_message(owner_row["telegram_id"], text, parse_mode="HTML")
        except Exception:
            logging.exception("Owner notification failed")


@router.message(F.text == "📊 Отчёт", StateFilter(None))
async def report_start(message: Message):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    if not objects:
        await message.answer("Нет объектов для отчёта.")
        return
    report_selection[message.from_user.id] = set()
    builder = InlineKeyboardBuilder()
    for item in objects:
        builder.button(text=f"⬜ 🏗 {item['name']}", callback_data=f"report_toggle:{item['id']}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Выбрать все", callback_data="report_all"))
    builder.row(InlineKeyboardButton(text="📊 Показать", callback_data="report_show"))
    builder.row(InlineKeyboardButton(text="⬅️ Отмена", callback_data="report_cancel"))
    await message.answer("Выбери объекты:", reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("report_toggle:"))
async def report_toggle(callback: CallbackQuery):
    object_id = int(callback.data.split(":")[1])
    selected = report_selection.setdefault(callback.from_user.id, set())
    selected.symmetric_difference_update({object_id})
    company_id = await current_company(callback)
    row = await membership(callback.from_user.id, company_id)
    objects = await available_objects(company_id, callback.from_user.id, row["role"])
    builder = InlineKeyboardBuilder()
    for item in objects:
        mark = "☑️" if item["id"] in selected else "⬜"
        builder.button(text=f"{mark} 🏗 {item['name']}", callback_data=f"report_toggle:{item['id']}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Выбрать все", callback_data="report_all"))
    builder.row(InlineKeyboardButton(text="📊 Показать", callback_data="report_show"))
    builder.row(InlineKeyboardButton(text="⬅️ Отмена", callback_data="report_cancel"))
    await callback.message.edit_reply_markup(reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(F.data == "report_all")
async def report_all(callback: CallbackQuery):
    company_id = await current_company(callback)
    row = await membership(callback.from_user.id, company_id)
    objects = await available_objects(company_id, callback.from_user.id, row["role"])
    report_selection[callback.from_user.id] = {item["id"] for item in objects}
    await callback.answer("Выбраны все")


@router.callback_query(F.data == "report_cancel")
async def report_cancel(callback: CallbackQuery):
    report_selection.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отчёт отменён.")
    await callback.answer()


@router.callback_query(F.data == "report_show")
async def report_show(callback: CallbackQuery):
    selected = report_selection.get(callback.from_user.id, set())
    if not selected:
        await callback.answer("Выбери хотя бы один объект.", show_alert=True)
        return
    company_id = await current_company(callback)
    row = await membership(callback.from_user.id, company_id)
    allowed_ids = {item["id"] for item in await available_objects(company_id, callback.from_user.id, row["role"])}
    selected &= allowed_ids
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, name, contract_amount, materials_included,
                   materials_markup_percent, advance_amount, status
            FROM objects WHERE id = ANY($1::int[]) ORDER BY id DESC
            """, list(selected)
        )
        text = "📊 <b>Отчёт по выбранным объектам</b>\n\n"
        for item in rows:
            material_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1 AND category = $2",
                item["id"], "🧱 Материалы"
            ))
            expense_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1", item["id"]
            ))
            contract_amount = float(item["contract_amount"])
            advance = float(item["advance_amount"])
            markup = float(item["materials_markup_percent"])
            material_markup = material_sum * markup / 100
            materials_billable = material_sum + material_markup if not item["materials_included"] else 0
            materials_margin = material_markup if not item["materials_included"] else 0
            contract_expenses = expense_sum - material_sum if not item["materials_included"] else expense_sum
            text += (
                f"🏗 <b>{item['name']}</b>\n"
                f"📌 {item['status']}\n"
                f"💰 Договор: {contract_amount:,.0f} ₽\n"
                f"💵 Аванс: {advance:,.0f} ₽\n"
                f"💳 Осталось получить по договору: {contract_amount - advance:,.0f} ₽\n"
                f"📦 Материалы: {'включены в договор' if item['materials_included'] else 'оплачиваются отдельно'}\n"
                f"🧱 Фактические материалы: {material_sum:,.0f} ₽\n"
                f"📈 Наценка: {markup:g}% ({material_markup:,.0f} ₽)\n"
                f"🧾 Клиенту за материалы: {materials_billable:,.0f} ₽\n"
                f"📉 Расходы в договорной части: {contract_expenses:,.0f} ₽\n"
                f"💼 Маржа на материалах: {materials_margin:,.0f} ₽\n"
                f"<b>📊 Остаток по договорной части: {contract_amount - contract_expenses:,.0f} ₽</b>\n\n"
            )
    await callback.message.edit_text(text, parse_mode="HTML")
    report_selection.pop(callback.from_user.id, None)
    await callback.answer()


@router.message(F.text == "⚙️ Настроить объект", StateFilter(None))
async def edit_start(message: Message, state: FSMContext):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    if not objects:
        await message.answer("Нет доступных объектов.")
        return
    await state.set_state(EditObject.object_id)
    await message.answer("Выбери объект:", reply_markup=object_menu(objects))


@router.message(EditObject.object_id)
async def edit_object(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    company_id = await current_company(message)
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Объект не найден.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"], role=row["role"])
    await state.set_state(EditObject.field)
    await message.answer("Что изменить?", reply_markup=edit_menu(row["role"]))


@router.message(EditObject.field)
async def edit_field(message: Message, state: FSMContext):
    data = await state.get_data()
    role = data["role"]
    field_map = {
        "💵 Изменить аванс": ("advance_amount", "Новый аванс:"),
        "📅 Изменить дату старта": ("start_date", "Новая дата старта ДД.ММ.ГГГГ:"),
        "⏰ Изменить дедлайн": ("deadline", "Новый дедлайн ДД.ММ.ГГГГ:"),
    }
    if message.text == "📦 Изменить учёт материалов" and role == ROLE_OWNER:
        await state.set_state(EditObject.materials)
        await message.answer("Выбери вариант:", reply_markup=materials_menu())
        return
    if message.text == "📈 Изменить наценку на материалы" and role == ROLE_OWNER:
        await state.set_state(EditObject.markup)
        await message.answer("Новая наценка 0–100%:", reply_markup=cancel_menu())
        return
    if message.text == "📌 Изменить статус":
        await state.set_state(EditObject.status)
        await message.answer("Новый статус:", reply_markup=statuses_menu())
        return
    if message.text == "👥 Управление доступом" and role == ROLE_OWNER:
        await access_menu(message, data["object_id"])
        return
    if message.text not in field_map or role != ROLE_OWNER:
        await message.answer("Выбери пункт кнопкой.")
        return
    field, prompt = field_map[message.text]
    await state.update_data(field_name=field)
    await state.set_state(EditObject.value)
    await message.answer(prompt, reply_markup=cancel_menu())


async def access_menu(message: Message, object_id: int):
    async with db_pool.acquire() as conn:
        object_row = await conn.fetchrow("SELECT company_id FROM objects WHERE id = $1", object_id)
        foremen = await conn.fetch(
            "SELECT telegram_id, name FROM company_members WHERE company_id = $1 AND role = $2",
            object_row["company_id"], ROLE_FOREMAN
        )
        assigned = await conn.fetch("SELECT telegram_id FROM object_members WHERE object_id = $1", object_id)
    if not foremen:
        await message.answer("В компании пока нет прорабов.")
        return
    assigned_ids = {row["telegram_id"] for row in assigned}
    builder = InlineKeyboardBuilder()
    for person in foremen:
        mark = "☑️" if person["telegram_id"] in assigned_ids else "⬜"
        name = person["name"] or str(person["telegram_id"])
        builder.button(text=f"{mark} {name}", callback_data=f"member:{object_id}:{person['telegram_id']}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Готово", callback_data="member_done"))
    await message.answer("Выбери прорабов с доступом:", reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("member:"))
async def toggle_member(callback: CallbackQuery):
    _, object_text, user_text = callback.data.split(":")
    object_id = int(object_text)
    user_id = int(user_text)
    async with db_pool.acquire() as conn:
        exists = await conn.fetchrow("SELECT id FROM object_members WHERE object_id = $1 AND telegram_id = $2", object_id, user_id)
        object_row = await conn.fetchrow("SELECT name, company_id FROM objects WHERE id = $1", object_id)
        company_row = await conn.fetchrow("SELECT name FROM companies WHERE id = $1", object_row["company_id"])
        if exists:
            await conn.execute("DELETE FROM object_members WHERE object_id = $1 AND telegram_id = $2", object_id, user_id)
            added = False
        else:
            await conn.execute("INSERT INTO object_members (object_id, telegram_id) VALUES ($1, $2)", object_id, user_id)
            added = True
        assigned = await conn.fetch("SELECT telegram_id FROM object_members WHERE object_id = $1", object_id)
    try:
        notification = (
            "✅ <b>Тебя назначили на объект</b>\n\n" if added
            else "❌ <b>Тебя отключили от объекта</b>\n\n"
        ) + f"🏗 {object_row['name']}\n🏢 {company_row['name']}"
        await bot.send_message(user_id, notification, parse_mode="HTML")
    except Exception:
        logging.exception("Cannot notify foreman")
    await refresh_access_keyboard(callback, object_id, assigned)
    await callback.answer("Уведомление отправлено" if added else "Доступ снят")


async def refresh_access_keyboard(callback: CallbackQuery, object_id: int, assigned):
    async with db_pool.acquire() as conn:
        object_row = await conn.fetchrow("SELECT company_id FROM objects WHERE id = $1", object_id)
        foremen = await conn.fetch(
            "SELECT telegram_id, name FROM company_members WHERE company_id = $1 AND role = $2",
            object_row["company_id"], ROLE_FOREMAN
        )
    assigned_ids = {row["telegram_id"] for row in assigned}
    builder = InlineKeyboardBuilder()
    for person in foremen:
        mark = "☑️" if person["telegram_id"] in assigned_ids else "⬜"
        builder.button(text=f"{mark} {person['name'] or person['telegram_id']}", callback_data=f"member:{object_id}:{person['telegram_id']}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Готово", callback_data="member_done"))
    await callback.message.edit_reply_markup(reply_markup=builder.as_markup())


@router.callback_query(F.data == "member_done")
async def member_done(callback: CallbackQuery):
    await callback.message.edit_text("✅ Доступ обновлён.")
    await callback.answer()


@router.message(EditObject.materials)
async def edit_materials(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери вариант кнопкой.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET materials_included = $1 WHERE id = $2", message.text == MATERIALS_OPTIONS[0], data["object_id"])
    await state.clear()
    await message.answer("✅ Учёт материалов обновлён.", reply_markup=owner_menu())


@router.message(EditObject.markup)
async def edit_markup(message: Message, state: FSMContext):
    try:
        value = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи значение от 0 до 100.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET materials_markup_percent = $1 WHERE id = $2", value, data["object_id"])
    await state.clear()
    await message.answer("✅ Наценка обновлена.", reply_markup=owner_menu())


@router.message(EditObject.status)
async def edit_status(message: Message, state: FSMContext):
    if message.text not in STATUSES:
        await message.answer("Выбери статус кнопкой.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET status = $1 WHERE id = $2", message.text, data["object_id"])
        owner_ids = await conn.fetch(
            """
            SELECT cm.telegram_id
            FROM company_members cm
            JOIN objects o ON o.company_id = cm.company_id
            WHERE o.id = $1 AND cm.role = $2 AND cm.telegram_id <> $3
            """, data["object_id"], ROLE_OWNER, message.from_user.id
        )
        object_name = await conn.fetchval("SELECT name FROM objects WHERE id = $1", data["object_id"])
    await notify_owners(
        owner_ids,
        "📌 <b>Изменён статус объекта</b>\n\n"
        f"🏗 {object_name}\n"
        f"👷 Изменил: {html.escape(message.from_user.full_name)}\n"
        f"📌 Новый статус: {message.text}"
    )
    await state.clear()
    await message.answer("✅ Статус обновлён.", reply_markup=menu_for_role(data["role"]))


@router.message(EditObject.value)
async def edit_value(message: Message, state: FSMContext):
    data = await state.get_data()
    value = message.text.strip()
    if data["field_name"] == "advance_amount":
        try:
            value = parse_amount(value, zero_allowed=True)
        except ValueError:
            await message.answer("Введи аванс числом.")
            return
    elif data["field_name"] in ("start_date", "deadline") and not valid_date(value):
        await message.answer("Формат: ДД.ММ.ГГГГ.")
        return
    async with db_pool.acquire() as conn:
        await conn.execute(f"UPDATE objects SET {data['field_name']} = $1 WHERE id = $2", value, data["object_id"])
    await state.clear()
    await message.answer("✅ Данные обновлены.", reply_markup=menu_for_role(data["role"]))


async def expense_rows_for_user(user_id: int, company_id: int, role: str, object_id: int):
    async with db_pool.acquire() as conn:
        if role == ROLE_OWNER:
            return await conn.fetch(
                """
                SELECT e.id, e.object_id, e.amount, e.category, e.note, e.created_by, e.created_at
                FROM expenses e
                JOIN objects o ON o.id = e.object_id
                WHERE o.company_id = $1 AND e.object_id = $2
                ORDER BY e.created_at DESC
                """,
                company_id, object_id,
            )
        return await conn.fetch(
            """
            SELECT e.id, e.object_id, e.amount, e.category, e.note, e.created_by, e.created_at
            FROM expenses e
            JOIN objects o ON o.id = e.object_id
            WHERE o.company_id = $1 AND e.object_id = $2 AND e.created_by = $3
            ORDER BY e.created_at DESC
            """,
            company_id, object_id, user_id,
        )


async def notify_expense_event(message: Message, company_id: int, object_id: int, expense_id: int, title: str, body: str):
    async with db_pool.acquire() as conn:
        owner_ids = await conn.fetch(
            """
            SELECT cm.telegram_id
            FROM company_members cm
            WHERE cm.company_id = $1 AND cm.role = $2
            """,
            company_id, ROLE_OWNER
        )
        object_name = await conn.fetchval("SELECT name FROM objects WHERE id = $1", object_id)
    await notify_owners(
        owner_ids,
        f"{title}\n\n"
        f"🏗 {object_name}\n"
        f"👷 {html.escape(message.from_user.full_name)}\n"
        f"🧾 Расход #{expense_id}\n{body}"
    )


async def expense_manage_start(message: Message, state: FSMContext, action: str):
    company_id = await current_company(message)
    if not company_id:
        await no_company(message)
        return
    row = await membership(message.from_user.id, company_id)
    if not row:
        await no_company(message)
        return
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    if not objects:
        await message.answer("Нет доступных объектов.")
        return
    await state.clear()
    await state.update_data(action=action, role=row["role"])
    await state.set_state(ManageExpense.object_id)
    await message.answer("Выбери объект:", reply_markup=object_menu(objects))


@router.message(F.text == "✏️ Редактировать расход", StateFilter(None))
async def expense_edit_start(message: Message, state: FSMContext):
    await expense_manage_start(message, state, "edit")


@router.message(F.text == "🗑 Удалить расход", StateFilter(None))
async def expense_delete_start(message: Message, state: FSMContext):
    await expense_manage_start(message, state, "delete")


@router.message(ManageExpense.object_id)
async def expense_manage_object(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    data = await state.get_data()
    company_id = await current_company(message)
    row = await membership(message.from_user.id, company_id)
    objects = await available_objects(company_id, message.from_user.id, row["role"])
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Объект не найден.")
        return
    expenses = await expense_rows_for_user(message.from_user.id, company_id, row["role"], selected["id"])
    if not expenses:
        await state.clear()
        await message.answer("В этом объекте нет расходов для редактирования.", reply_markup=menu_for_role(row["role"]))
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"], role=row["role"])
    await state.set_state(ManageExpense.expense_id)
    await message.answer("Выбери расход:", reply_markup=expense_choice_menu(expenses))


@router.message(ManageExpense.expense_id)
async def expense_manage_choice(message: Message, state: FSMContext):
    text = message.text.strip()
    if text == "⬅️ Отмена":
        data = await state.get_data()
        role = data.get("role", ROLE_FOREMAN)
        await state.clear()
        await message.answer("Отменено.", reply_markup=menu_for_role(role))
        return
    try:
        expense_id = int(text.split(" — ", 1)[0].replace("🧾 ", ""))
    except ValueError:
        await message.answer("Выбери расход кнопкой.")
        return
    data = await state.get_data()
    company_id = await current_company(message)
    row = await membership(message.from_user.id, company_id)
    expenses = await expense_rows_for_user(message.from_user.id, company_id, row["role"], data["object_id"])
    selected = next((item for item in expenses if item["id"] == expense_id), None)
    if not selected:
        await message.answer("Такой расход не найден или недоступен для тебя.")
        return
    await state.update_data(expense_id=expense_id, expense_amount=selected["amount"], expense_category=selected["category"], expense_note=selected["note"])
    if data["action"] == "edit":
        await state.set_state(ManageExpense.field)
        await message.answer("Что изменить в расходе?", reply_markup=expense_edit_menu())
        return
    await state.set_state(ManageExpense.confirm_delete)
    await message.answer(
        f"Удалить расход #{expense_id}\n💰 {float(selected['amount']):,.0f} ₽\n📌 {selected['category']}\n📝 {selected['note'] or 'без комментария'}?",
        reply_markup=expense_delete_menu()
    )


@router.message(ManageExpense.field)
async def expense_manage_field(message: Message, state: FSMContext):
    if message.text == "💰 Изменить сумму":
        await state.update_data(field_name="amount")
        await state.set_state(ManageExpense.value)
        await message.answer("Новая сумма расхода:", reply_markup=cancel_menu())
        return
    if message.text == "📌 Изменить категорию":
        await state.update_data(field_name="category")
        await state.set_state(ManageExpense.value)
        await message.answer("Новая категория расхода:", reply_markup=categories_menu())
        return
    if message.text == "📝 Изменить комментарий":
        await state.update_data(field_name="note")
        await state.set_state(ManageExpense.value)
        await message.answer("Новый комментарий к расходу:", reply_markup=cancel_menu())
        return
    if message.text == "🗑 Удалить расход":
        await state.set_state(ManageExpense.confirm_delete)
        data = await state.get_data()
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT amount, category, note FROM expenses WHERE id = $1", data["expense_id"])
        await message.answer(
            f"Удалить расход #{data['expense_id']}\n💰 {float(row['amount']):,.0f} ₽\n📌 {row['category']}\n📝 {row['note'] or 'без комментария'}?",
            reply_markup=expense_delete_menu()
        )
        return
    if message.text == "⬅️ Отмена":
        data = await state.get_data()
        role = data.get("role", ROLE_FOREMAN)
        await state.clear()
        await message.answer("Отменено.", reply_markup=menu_for_role(role))
        return
    await message.answer("Выбери действие кнопкой.")


@router.message(ManageExpense.value)
async def expense_manage_value(message: Message, state: FSMContext):
    data = await state.get_data()
    field_name = data["field_name"]
    try:
        if field_name == "amount":
            value = parse_amount(message.text)
        elif field_name == "category":
            if message.text not in CATEGORIES:
                await message.answer("Выбери категорию кнопкой.")
                return
            value = message.text
        elif field_name == "note":
            value = message.text.strip()
            if len(value) < 2:
                await message.answer("Напиши комментарий длиной не меньше 2 символов.")
                return
        else:
            value = message.text.strip()
    except ValueError:
        await message.answer("Введи корректное значение.")
        return
    async with db_pool.acquire() as conn:
        old_row = await conn.fetchrow("SELECT * FROM expenses WHERE id = $1", data["expense_id"])
        if not old_row:
            await state.clear()
            await message.answer("Расход уже удалён.", reply_markup=menu_for_role(data.get("role", ROLE_FOREMAN)))
            return
        await conn.execute(
            f"UPDATE expenses SET {field_name} = $1 WHERE id = $2",
            value, data["expense_id"]
        )
    await notify_expense_event(
        message,
        await current_company(message),
        data["object_id"],
        data["expense_id"],
        "✏️ <b>Расход изменён</b>",
        (
            f"💰 Было: {float(old_row['amount']):,.0f} ₽ → {float(value):,.0f} ₽\n"
            if field_name == "amount"
            else ""
        ) + (
            f"📌 Было: {old_row['category']} → {value}\n"
            if field_name == "category"
            else ""
        ) + (
            f"📝 Было: {html.escape(str(old_row['note'] or 'без комментария'))} → {html.escape(str(value))}"
            if field_name == "note"
            else ""
        )
    )
    await state.clear()
    await message.answer("✅ Расход обновлён.", reply_markup=menu_for_role(data["role"]))


@router.message(ManageExpense.confirm_delete)
async def expense_delete_confirm(message: Message, state: FSMContext):
    if message.text == "✅ Да, удалить":
        data = await state.get_data()
        async with db_pool.acquire() as conn:
            old_row = await conn.fetchrow("SELECT * FROM expenses WHERE id = $1", data["expense_id"])
            if not old_row:
                await state.clear()
                await message.answer("Расход уже удалён.", reply_markup=menu_for_role(data.get("role", ROLE_FOREMAN)))
                return
            await conn.execute("DELETE FROM expenses WHERE id = $1", data["expense_id"])
        await notify_expense_event(
            message,
            await current_company(message),
            data["object_id"],
            data["expense_id"],
            "🗑 <b>Расход удалён</b>",
            f"💰 Сумма: {float(old_row['amount']):,.0f} ₽\n📌 Категория: {old_row['category']}\n📝 Комментарий: {html.escape(str(old_row['note'] or 'без комментария'))}"
        )
        await state.clear()
        await message.answer("✅ Расход удалён.", reply_markup=menu_for_role(data["role"]))
        return
    if message.text in ("❌ Нет, оставить", "⬅️ Отмена"):
        data = await state.get_data()
        role = data.get("role", ROLE_FOREMAN)
        await state.clear()
        await message.answer("Удаление отменено.", reply_markup=menu_for_role(role))
        return
    await message.answer("Подтверди удаление кнопкой.")


# ---------------- Media upload ----------------

async def media_objects(user_id: int):
    company_id = active_company.get(user_id)
    if not company_id:
        rows = await companies_for_user(user_id)
        if len(rows) == 1:
            company_id = rows[0]["id"]
            active_company[user_id] = company_id
    if not company_id:
        return []
    row = await membership(user_id, company_id)
    if not row:
        return []
    return await available_objects(company_id, user_id, row["role"])


async def finish_album(user_id: int, group_id: str):
    key = (user_id, group_id)
    await asyncio.sleep(1.3)
    items = album_buffers.pop(key, [])
    album_tasks.pop(key, None)
    if not items:
        return
    pending_media[user_id] = [
        {"file_id": row["file_id"], "media_type": row["media_type"]}
        for row in items
    ]
    await bot.send_message(
        items[0]["chat_id"],
        "Фото получены. К какому объекту относится этот альбом?",
        reply_markup=object_menu(await media_objects(user_id))
    )


@router.message(F.photo | F.video, StateFilter(None))
async def receive_media(message: Message, state: FSMContext):
    objects = await media_objects(message.from_user.id)
    if not objects:
        await no_company(message)
        return
    if message.photo:
        file_id, media_type = message.photo[-1].file_id, "photo"
    else:
        file_id, media_type = message.video.file_id, "video"
    if message.media_group_id:
        key = (message.from_user.id, message.media_group_id)
        album_buffers[key].append({"chat_id": message.chat.id, "file_id": file_id, "media_type": media_type})
        if key not in album_tasks:
            album_tasks[key] = asyncio.create_task(finish_album(*key))
        return
    pending_media[message.from_user.id] = [{"file_id": file_id, "media_type": media_type}]
    await state.set_state(AddMedia.object_id)
    await message.answer("К какому объекту относится это фото/видео?", reply_markup=object_menu(objects))


@router.message(AddMedia.object_id)
async def media_object(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return
    objects = await media_objects(message.from_user.id)
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Объект не найден или недоступен.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(AddMedia.caption)
    await message.answer("Добавь общий комментарий или отправь «-».", reply_markup=cancel_menu())


@router.message(AddMedia.caption)
async def media_caption(message: Message, state: FSMContext):
    caption = message.text.strip()
    if caption == "-":
        caption = None
    data = await state.get_data()
    items = pending_media.pop(message.from_user.id, None)
    if not data.get("object_id") or not items:
        await state.clear()
        await message.answer("Не нашёл выбранный объект или файл. Отправь медиа заново.", reply_markup=foreman_menu())
        return

    try:
        async with db_pool.acquire() as conn:
            group_id = await conn.fetchval(
                """
                INSERT INTO media_groups (object_id, uploaded_by, caption)
                VALUES ($1, $2, $3) RETURNING id
                """, data["object_id"], message.from_user.id, caption
            )
            for item in items:
                await conn.execute(
                    """
                    INSERT INTO media (group_id, telegram_file_id, media_type)
                    VALUES ($1, $2, $3)
                    """, group_id, item["file_id"], item["media_type"]
                )
            owner_ids = await conn.fetch(
                """
                SELECT cm.telegram_id
                FROM company_members cm
                JOIN objects o ON o.company_id = cm.company_id
                WHERE o.id = $1 AND cm.role = $2 AND cm.telegram_id <> $3
                """, data["object_id"], ROLE_OWNER, message.from_user.id
            )

        await notify_owners(
            owner_ids,
            "📸 <b>Новый фото-/видеоотчёт</b>\n\n"
            f"🏗 {data['object_name']}\n"
            f"👷 Отправил: {html.escape(message.from_user.full_name)}\n"
            f"📸 Файлов: {len(items)}\n"
            f"📝 Комментарий: {html.escape(caption) if caption else 'нет'}"
        )

        await state.clear()
        company_id = await current_company(message)
        row = await membership(message.from_user.id, company_id)
        await message.answer(
            f"✅ Сохранено в объект «{data['object_name']}».\n📸 Файлов: {len(items)}",
            reply_markup=menu_for_role(row["role"])
        )
    except Exception:
        logging.exception("Media save failed")
        await state.clear()
        await message.answer("Ошибка сохранения медиа. Попробуй отправить ещё раз.", reply_markup=foreman_menu())


# ---------------- Media calendar ----------------

@router.message(F.text == "🖼 Медиа объекта", StateFilter(None))
async def media_start(message: Message, state: FSMContext):
    objects = await media_objects(message.from_user.id)
    if not objects:
        await no_company(message)
        return
    await state.set_state(ViewMedia.object_id)
    await message.answer("Выбери объект:", reply_markup=object_menu(objects))


@router.message(ViewMedia.object_id)
async def media_choose_object(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    objects = await media_objects(message.from_user.id)
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Объект не найден.")
        return
    await state.clear()
    await message.answer(
        f"🖼 <b>Дневник объекта</b>\n🏗 {selected['name']}\n\nВыбери период:",
        parse_mode="HTML", reply_markup=period_keyboard(selected["id"])
    )



def period_keyboard(object_id: int):
    builder = InlineKeyboardBuilder()
    builder.button(text="📅 Сегодня", callback_data=f"period:{object_id}:today")
    builder.button(text="📅 Вчера", callback_data=f"period:{object_id}:yesterday")
    builder.button(text="📅 7 дней", callback_data=f"period:{object_id}:7")
    builder.button(text="📅 30 дней", callback_data=f"period:{object_id}:30")
    builder.button(text="🗓 Календарь", callback_data=f"calendar:{object_id}:0")
    builder.adjust(2)
    return builder.as_markup()


async def date_range(kind: str):
    today = date.today()
    if kind == "today":
        return today, today
    if kind == "yesterday":
        value = today - timedelta(days=1)
        return value, value
    return today - timedelta(days=int(kind) - 1), today


async def media_counts(object_id: int, year: int, month: int):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT created_at::date AS day, COUNT(*) AS count
            FROM media_groups
            WHERE object_id = $1
              AND EXTRACT(YEAR FROM created_at) = $2
              AND EXTRACT(MONTH FROM created_at) = $3
            GROUP BY created_at::date
            """, object_id, year, month
        )
    return {row["day"].day: int(row["count"]) for row in rows}


async def send_media_for_period(chat_id: int, object_id: int, start: date, end: date):
    async with db_pool.acquire() as conn:
        groups = await conn.fetch(
            """
            SELECT id, caption, created_at
            FROM media_groups
            WHERE object_id = $1 AND created_at::date BETWEEN $2 AND $3
            ORDER BY created_at DESC
            """, object_id, start, end
        )
        if not groups:
            return None
        files_total = 0
        for group in groups:
            files = await conn.fetch(
                "SELECT telegram_file_id, media_type FROM media WHERE group_id = $1 ORDER BY id",
                group["id"]
            )
            if not files:
                continue
            files_total += len(files)
            caption = group["created_at"].strftime("%d.%m.%Y %H:%M")
            if group["caption"]:
                caption += "\n" + html.escape(group["caption"])
            media = []
            for index, item in enumerate(files):
                item_caption = caption if index == 0 else None
                if item["media_type"] == "photo":
                    media.append(InputMediaPhoto(media=item["telegram_file_id"], caption=item_caption, parse_mode="HTML"))
                else:
                    media.append(InputMediaVideo(media=item["telegram_file_id"], caption=item_caption, parse_mode="HTML"))
            for offset in range(0, len(media), 10):
                batch = media[offset:offset + 10]
                if len(batch) == 1:
                    if batch[0].type == "photo":
                        await bot.send_photo(chat_id, batch[0].media, caption=caption, parse_mode="HTML")
                    else:
                        await bot.send_video(chat_id, batch[0].media, caption=caption, parse_mode="HTML")
                else:
                    await bot.send_media_group(chat_id, media=batch)
        return len(groups), files_total


@router.callback_query(F.data.startswith("period:"))
async def period(callback: CallbackQuery):
    _, object_id, kind = callback.data.split(":")
    start, end = await date_range(kind)
    result = await send_media_for_period(callback.message.chat.id, int(object_id), start, end)
    if not result:
        await callback.message.answer("За этот период публикаций нет.")
    else:
        await callback.message.answer(f"📊 Публикаций: {result[0]}\n📸 Файлов: {result[1]}")
    await callback.answer()


MONTHS = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"
]


def shift_month(year: int, month: int, offset: int):
    value = year * 12 + month - 1 + offset
    return value // 12, value % 12 + 1


async def calendar_markup(object_id: int, year: int, month: int):
    counts = await media_counts(object_id, year, month)
    previous_year, previous_month = shift_month(year, month, -1)
    next_year, next_month = shift_month(year, month, 1)
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="◀️", callback_data=f"calendar:{object_id}:{previous_year}:{previous_month}"),
        InlineKeyboardButton(text=f"{MONTHS[month - 1]} {year}", callback_data="calendar_noop"),
        InlineKeyboardButton(text="▶️", callback_data=f"calendar:{object_id}:{next_year}:{next_month}"),
    )
    for text in ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]:
        builder.button(text=text, callback_data="calendar_noop")
    builder.adjust(7)
    first = date(year, month, 1)
    next_month_date = date(*shift_month(year, month, 1), 1)
    for _ in range(first.weekday()):
        builder.button(text="·", callback_data="calendar_noop")
    for day in range(1, (next_month_date - first).days + 1):
        label = f"📸{day}" if day in counts else str(day)
        builder.button(text=label, callback_data=f"day:{object_id}:{year:04d}-{month:02d}-{day:02d}")
    builder.adjust(7)
    builder.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"back_period:{object_id}"))
    return builder.as_markup()


@router.callback_query(F.data.startswith("calendar:"))
async def calendar(callback: CallbackQuery):
    parts = callback.data.split(":")
    object_id = int(parts[1])
    if len(parts) == 3 and parts[2] == "0":
        today = date.today()
        year, month = today.year, today.month
    else:
        year, month = int(parts[2]), int(parts[3])
    await callback.message.edit_reply_markup(reply_markup=await calendar_markup(object_id, year, month))
    await callback.answer()


@router.callback_query(F.data.startswith("day:"))
async def calendar_day(callback: CallbackQuery):
    _, object_id, iso = callback.data.split(":")
    value = date.fromisoformat(iso)
    result = await send_media_for_period(callback.message.chat.id, int(object_id), value, value)
    if not result:
        await callback.message.answer(f"За {value.strftime('%d.%m.%Y')} публикаций нет.")
    else:
        await callback.message.answer(f"📅 {value.strftime('%d.%m.%Y')}\nПубликаций: {result[0]}\n📸 Файлов: {result[1]}")
    await callback.answer()


@router.callback_query(F.data.startswith("back_period:"))
async def back_period(callback: CallbackQuery):
    object_id = int(callback.data.split(":")[1])
    await callback.message.edit_reply_markup(reply_markup=period_keyboard(object_id))
    await callback.answer()


@router.callback_query(F.data == "calendar_noop")
async def calendar_noop(callback: CallbackQuery):
    await callback.answer()


@router.message()
async def fallback(message: Message):
    company_id = await current_company(message)
    role = ROLE_FOREMAN
    if company_id:
        row = await membership(message.from_user.id, company_id)
        if row:
            role = row["role"]
    await message.answer("Используй кнопки меню или /start.", reply_markup=menu_for_role(role))


async def main():
    global bot
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")
    if not DATABASE_URL:
        raise RuntimeError("Не задан DATABASE_URL")
    await init_db()
    bot = Bot(TOKEN)
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
