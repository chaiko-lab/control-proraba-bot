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
bot_instance: Bot | None = None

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
media_album_buffers: dict[tuple[int, str], list[dict]] = defaultdict(list)
media_album_tasks: dict[tuple[int, str], asyncio.Task] = {}
pending_media_albums: dict[int, list[dict]] = {}


class CreateCompany(StatesGroup):
    entering_name = State()


class AddExpense(StatesGroup):
    choosing_object = State()
    entering_amount = State()
    choosing_category = State()
    entering_note = State()


class AddObject(StatesGroup):
    entering_name = State()
    entering_contract_amount = State()
    choosing_materials = State()
    entering_markup = State()
    choosing_extra_fields = State()
    entering_advance = State()
    entering_start_date = State()
    entering_deadline = State()
    choosing_status = State()


class EditObject(StatesGroup):
    choosing_object = State()
    choosing_field = State()
    entering_value = State()
    choosing_status = State()
    choosing_materials = State()
    entering_markup = State()


class AddMedia(StatesGroup):
    choosing_object = State()
    entering_caption = State()


class ViewMedia(StatesGroup):
    choosing_object = State()


async def init_db():
    global db_pool
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS companies (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                owner_telegram_id BIGINT NOT NULL,
                invite_code TEXT UNIQUE,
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
                group_id INTEGER NOT NULL REFERENCES media_groups(id) ON DELETE CASCADE,
                telegram_file_id TEXT NOT NULL,
                media_type TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_media_groups_object_date
            ON media_groups (object_id, created_at DESC)
        """)


def main_menu_owner():
    builder = ReplyKeyboardBuilder()
    for text in [
        "➕ Новый объект", "📂 Мои объекты", "💸 Добавить расход", "📊 Отчёт",
        "🖼 Медиа объекта", "⚙️ Настроить объект", "👥 Пригласить прораба", "🏢 Мои компании"
    ]:
        builder.button(text=text)
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def main_menu_foreman():
    builder = ReplyKeyboardBuilder()
    for text in [
        "📂 Мои объекты", "💸 Добавить расход", "📊 Отчёт",
        "🖼 Медиа объекта", "⚙️ Настроить объект", "🏢 Мои компании"
    ]:
        builder.button(text=text)
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def cancel_keyboard():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True)


def skip_cancel_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⏭ Пропустить")], [KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def objects_keyboard(objects):
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=f"🏗 {item['name']}")] for item in objects]
        + [[KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def categories_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=value)] for value in CATEGORIES]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def materials_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=value)] for value in MATERIALS_OPTIONS]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def status_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=value)] for value in STATUSES]
        + [[KeyboardButton(text="⏭ Пропустить")], [KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def extra_fields_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Заполнить дополнительные данные")],
            [KeyboardButton(text="⏭ Пропустить")],
            [KeyboardButton(text="⬅️ Отмена")],
        ], resize_keyboard=True
    )


def object_fields_keyboard(role: str):
    rows = (
        [
            "📦 Изменить учёт материалов", "📈 Изменить наценку на материалы",
            "💵 Изменить аванс", "📅 Изменить дату старта", "⏰ Изменить дедлайн",
            "📌 Изменить статус", "👥 Управление доступом"
        ] if role == ROLE_OWNER else ["📌 Изменить статус"]
    )
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=value)] for value in rows]
        + [[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True
    )


def parse_amount(value: str, allow_zero: bool = False) -> float:
    amount = float(value.replace(" ", "").replace(",", "."))
    if (allow_zero and amount >= 0) or (not allow_zero and amount > 0):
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


def format_optional(value):
    return value if value else "не указано"


def materials_markup_text(materials_included: bool, markup_percent: float) -> str:
    return "включены в договор" if materials_included else f"отдельно, наценка {float(markup_percent):g}%"


def main_keyboard_for_role(role: str):
    return main_menu_owner() if role == ROLE_OWNER else main_menu_foreman()


async def get_membership(telegram_id: int, company_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM company_members WHERE telegram_id = $1 AND company_id = $2",
            telegram_id, company_id
        )


async def get_user_companies(telegram_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT c.id, c.name, cm.role
            FROM companies c
            JOIN company_members cm ON cm.company_id = c.id
            WHERE cm.telegram_id = $1 ORDER BY c.id
            """, telegram_id
        )


async def get_active_company(message_or_callback) -> int | None:
    user_id = message_or_callback.from_user.id
    if user_id in active_company:
        return active_company[user_id]
    companies = await get_user_companies(user_id)
    if len(companies) == 1:
        active_company[user_id] = companies[0]["id"]
        return companies[0]["id"]
    return None


async def send_no_company_message(message: Message):
    await message.answer(
        "У тебя пока нет ни одной компании.\n\n"
        "Если ты владелец бизнеса — создай компанию: /create_company\n"
        "Если тебе прислали ссылку-приглашение — перейди по ней ещё раз."
    )


async def get_objects_for_user(company_id: int, telegram_id: int, role: str):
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
            """, company_id, telegram_id
        )


def build_report_keyboard(objects, selected_ids: set[int]):
    builder = InlineKeyboardBuilder()
    for item in objects:
        mark = "☑️" if item["id"] in selected_ids else "⬜"
        builder.button(text=f"{mark} 🏗 {item['name']}", callback_data=f"report_toggle:{item['id']}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Выбрать все", callback_data="report_select_all"))
    builder.row(InlineKeyboardButton(text="📊 Показать отчёт", callback_data="report_show"))
    builder.row(InlineKeyboardButton(text="⬅️ Отмена", callback_data="report_cancel"))
    return builder.as_markup()


async def build_report_text(company_id: int, telegram_id: int, role: str, object_ids: set[int]) -> str:
    objects = [item for item in await get_objects_for_user(company_id, telegram_id, role) if item["id"] in object_ids]
    if not objects:
        return "Не выбрано ни одного объекта."
    text = "📊 <b>Отчёт по выбранным объектам</b>\n\n"
    async with db_pool.acquire() as conn:
        for item in objects:
            object_id = item["id"]
            contract_amount = float(item["contract_amount"])
            markup_percent = float(item["materials_markup_percent"])
            advance = float(item["advance_amount"])
            material_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1 AND category = $2",
                object_id, "🧱 Материалы"
            ))
            expense_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1", object_id
            ))
            material_markup = material_sum * markup_percent / 100
            materials_billable = material_sum + material_markup if not item["materials_included"] else 0
            contract_expenses = expense_sum - material_sum if not item["materials_included"] else expense_sum
            text += (
                f"<b>{item['name']}</b>\n📌 {item['status']}\n"
                f"💰 Договор: {contract_amount:,.0f} ₽\n💵 Аванс: {advance:,.0f} ₽\n"
                f"💳 Осталось получить: {contract_amount - advance:,.0f} ₽\n"
                f"📦 Материалы: {'включены в договор' if item['materials_included'] else 'отдельно'}\n"
                f"🧱 Фактические материалы: {material_sum:,.0f} ₽\n"
                f"📈 Наценка: {markup_percent:g}% ({material_markup:,.0f} ₽)\n"
                f"🧾 Клиенту за материалы: {materials_billable:,.0f} ₽\n"
                f"📉 Расходы в договорной части: {contract_expenses:,.0f} ₽\n"
                f"<b>📊 Остаток по договорной части: {contract_amount - contract_expenses:,.0f} ₽</b>\n\n"
            )
    return text


# ---------------- Компании ----------------

@router.message(CommandStart(deep_link=True))
async def start_with_payload(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    payload = command.args
    if payload and payload.startswith("join_"):
        invite_code = payload.replace("join_", "", 1)
        async with db_pool.acquire() as conn:
            company = await conn.fetchrow("SELECT id, name FROM companies WHERE invite_code = $1", invite_code)
            if not company:
                await message.answer("Ссылка-приглашение недействительна. Попроси новую ссылку у директора.")
                return
            existing = await conn.fetchrow(
                "SELECT id FROM company_members WHERE company_id = $1 AND telegram_id = $2",
                company["id"], message.from_user.id
            )
            if not existing:
                await conn.execute(
                    "INSERT INTO company_members (company_id, telegram_id, name, role) VALUES ($1, $2, $3, $4)",
                    company["id"], message.from_user.id, message.from_user.full_name, ROLE_FOREMAN
                )
        active_company[message.from_user.id] = company["id"]
        await message.answer(
            f"✅ Ты присоединился к компании <b>{company['name']}</b> как прораб.\n\n"
            "Директор должен подключить тебя к конкретным объектам.",
            parse_mode="HTML", reply_markup=main_menu_foreman()
        )
        return
    await start(message, state)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    companies = await get_user_companies(message.from_user.id)
    if not companies:
        await message.answer(
            "Привет! Я «Контроль прораба».\n\n"
            "Если ты владелец бизнеса — создай компанию командой /create_company\n"
            "Если тебе прислали ссылку — перейди по ней."
        )
        return
    if len(companies) == 1:
        active_company[message.from_user.id] = companies[0]["id"]
        await message.answer(
            f"Привет! Ты в компании <b>{companies[0]['name']}</b>.",
            parse_mode="HTML", reply_markup=main_keyboard_for_role(companies[0]["role"])
        )
        return
    await show_companies_list(message)


async def show_companies_list(message: Message):
    companies = await get_user_companies(message.from_user.id)
    builder = InlineKeyboardBuilder()
    for company in companies:
        label = "владелец" if company["role"] == ROLE_OWNER else "прораб"
        builder.button(text=f"🏢 {company['name']} ({label})", callback_data=f"switch_company:{company['id']}")
    builder.adjust(1)
    await message.answer("Выбери компанию, с которой хочешь работать:", reply_markup=builder.as_markup())


@router.message(F.text == "🏢 Мои компании", StateFilter(None))
async def my_companies(message: Message):
    await show_companies_list(message)


@router.callback_query(F.data.startswith("switch_company:"))
async def switch_company(callback: CallbackQuery):
    company_id = int(callback.data.split(":")[1])
    active_company[callback.from_user.id] = company_id
    membership = await get_membership(callback.from_user.id, company_id)
    await callback.message.edit_text("✅ Компания выбрана.")
    await callback.message.answer("Главное меню обновлено.", reply_markup=main_keyboard_for_role(membership["role"]))
    await callback.answer()


@router.message(Command("create_company"), StateFilter(None))
async def create_company_start(message: Message, state: FSMContext):
    await state.set_state(CreateCompany.entering_name)
    await message.answer("Как называется твоя компания?", reply_markup=cancel_keyboard())


@router.message(CreateCompany.entering_name)
async def create_company_finish(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2:
        await message.answer("Название слишком короткое.")
        return
    invite_code = secrets.token_hex(4)
    async with db_pool.acquire() as conn:
        company_id = await conn.fetchval(
            "INSERT INTO companies (name, owner_telegram_id, invite_code) VALUES ($1, $2, $3) RETURNING id",
            name, message.from_user.id, invite_code
        )
        await conn.execute(
            "INSERT INTO company_members (company_id, telegram_id, name, role) VALUES ($1, $2, $3, $4)",
            company_id, message.from_user.id, message.from_user.full_name, ROLE_OWNER
        )
    active_company[message.from_user.id] = company_id
    await state.clear()
    await message.answer(f"✅ Компания <b>{name}</b> создана. Ты — владелец.", parse_mode="HTML", reply_markup=main_menu_owner())


@router.message(F.text == "👥 Пригласить прораба", StateFilter(None))
async def invite_foreman(message: Message, bot: Bot):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    if not membership or membership["role"] != ROLE_OWNER:
        await message.answer("Приглашать прорабов может только владелец компании.")
        return
    async with db_pool.acquire() as conn:
        company = await conn.fetchrow("SELECT invite_code, name FROM companies WHERE id = $1", company_id)
    link = await create_start_link(bot, f"join_{company['invite_code']}", encode=False)
    await message.answer(f"Ссылка для входа в «{company['name']}»:\n\n{link}\n\nПосле входа подключи прораба к объектам через «⚙️ Настроить объект».")


@router.message(F.text == "⬅️ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    company_id = await get_active_company(message)
    role = ROLE_FOREMAN
    if company_id:
        membership = await get_membership(message.from_user.id, company_id)
        if membership:
            role = membership["role"]
    await message.answer("Действие отменено.", reply_markup=main_keyboard_for_role(role))


# ---------------- Объекты ----------------

@router.message(F.text == "➕ Новый объект", StateFilter(None))
async def new_object(message: Message, state: FSMContext):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    if not membership or membership["role"] != ROLE_OWNER:
        await message.answer("Создавать объекты может только владелец компании.")
        return
    await state.set_state(AddObject.entering_name)
    await message.answer("Шаг 1. Напиши название объекта.", reply_markup=cancel_keyboard())


@router.message(AddObject.entering_name)
async def object_name_entered(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2:
        await message.answer("Название слишком короткое.")
        return
    await state.update_data(name=name)
    await state.set_state(AddObject.entering_contract_amount)
    await message.answer("Шаг 2. Введи сумму договора или сметы.", reply_markup=cancel_keyboard())


@router.message(AddObject.entering_contract_amount)
async def object_contract_amount_entered(message: Message, state: FSMContext):
    try:
        amount = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи положительную сумму числом.")
        return
    await state.update_data(contract_amount=amount)
    await state.set_state(AddObject.choosing_materials)
    await message.answer("Входят ли материалы в сумму договора / сметы?", reply_markup=materials_keyboard())


@router.message(AddObject.choosing_materials)
async def materials_choice(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери вариант кнопкой.")
        return
    included = message.text == MATERIALS_OPTIONS[0]
    await state.update_data(materials_included=included)
    if included:
        await state.update_data(materials_markup_percent=0)
        await state.set_state(AddObject.choosing_extra_fields)
        await message.answer("Материалы включены. Заполнить дополнительные поля?", reply_markup=extra_fields_keyboard())
        return
    await state.set_state(AddObject.entering_markup)
    await message.answer("Укажи наценку на материалы в процентах. Если нет — 0.", reply_markup=cancel_keyboard())


@router.message(AddObject.entering_markup)
async def object_markup_entered(message: Message, state: FSMContext):
    try:
        markup = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи процент от 0 до 100.")
        return
    await state.update_data(materials_markup_percent=markup)
    await state.set_state(AddObject.choosing_extra_fields)
    await message.answer("Заполнить дополнительные поля?", reply_markup=extra_fields_keyboard())


@router.message(AddObject.choosing_extra_fields)
async def extra_fields_choice(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await save_new_object(message, state)
        return
    if message.text != "✅ Заполнить дополнительные данные":
        await message.answer("Выбери кнопку.")
        return
    await state.set_state(AddObject.entering_advance)
    await message.answer("Укажи полученный аванс. Можно 0 или пропусти.", reply_markup=skip_cancel_keyboard())


@router.message(AddObject.entering_advance)
async def object_advance_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(advance_amount=0)
    else:
        try:
            await state.update_data(advance_amount=parse_amount(message.text, allow_zero=True))
        except ValueError:
            await message.answer("Введи аванс числом, включая 0.")
            return
    await state.set_state(AddObject.entering_start_date)
    await message.answer("Дата старта в формате ДД.ММ.ГГГГ или пропусти.", reply_markup=skip_cancel_keyboard())


@router.message(AddObject.entering_start_date)
async def object_start_date_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(start_date=None)
    elif valid_date(message.text.strip()):
        await state.update_data(start_date=message.text.strip())
    else:
        await message.answer("Используй формат ДД.ММ.ГГГГ или пропусти.")
        return
    await state.set_state(AddObject.entering_deadline)
    await message.answer("Дедлайн в формате ДД.ММ.ГГГГ или пропусти.", reply_markup=skip_cancel_keyboard())


@router.message(AddObject.entering_deadline)
async def object_deadline_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(deadline=None)
    elif valid_date(message.text.strip()):
        await state.update_data(deadline=message.text.strip())
    else:
        await message.answer("Используй формат ДД.ММ.ГГГГ или пропусти.")
        return
    await state.set_state(AddObject.choosing_status)
    await message.answer("Выбери статус или пропусти:", reply_markup=status_keyboard())


@router.message(AddObject.choosing_status)
async def object_status_selected(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(status=STATUSES[0])
    elif message.text in STATUSES:
        await state.update_data(status=message.text)
    else:
        await message.answer("Выбери статус кнопкой.")
        return
    await save_new_object(message, state)


async def save_new_object(message: Message, state: FSMContext):
    data = await state.get_data()
    company_id = await get_active_company(message)
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO objects
            (company_id, created_by, name, contract_amount, materials_included, materials_markup_percent,
             advance_amount, start_date, deadline, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            """,
            company_id, message.from_user.id, data["name"], data["contract_amount"],
            data.get("materials_included", True), data.get("materials_markup_percent", 0),
            data.get("advance_amount", 0), data.get("start_date"), data.get("deadline"),
            data.get("status", STATUSES[0])
        )
    await state.clear()
    await message.answer(
        "✅ <b>Объект добавлен</b>\n\n"
        f"🏗 {data['name']}\n💰 Договор: {data['contract_amount']:,.0f} ₽\n"
        f"📦 Материалы: {materials_markup_text(data.get('materials_included', True), data.get('materials_markup_percent', 0))}",
        parse_mode="HTML", reply_markup=main_menu_owner()
    )


@router.message(F.text == "📂 Мои объекты", StateFilter(None))
async def objects_list(message: Message):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    if not objects:
        await message.answer("Объектов пока нет или тебе не назначили ни одного объекта.")
        return
    text = "📂 <b>Мои объекты</b>\n\n"
    for item in objects:
        text += (
            f"🏗 <b>{item['name']}</b>\n💰 Договор: {item['contract_amount']:,.0f} ₽\n"
            f"📦 Материалы: {materials_markup_text(item['materials_included'], item['materials_markup_percent'])}\n"
            f"💵 Аванс: {item['advance_amount']:,.0f} ₽\n📅 Старт: {format_optional(item['start_date'])}\n"
            f"⏰ Дедлайн: {format_optional(item['deadline'])}\n📌 Статус: {item['status']}\n\n"
        )
    await message.answer(text, parse_mode="HTML")


# ---------------- Расходы ----------------

@router.message(F.text == "💸 Добавить расход", StateFilter(None))
async def add_expense(message: Message, state: FSMContext):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    if not objects:
        await message.answer("Нет доступных объектов для добавления расхода.")
        return
    await state.set_state(AddExpense.choosing_object)
    await message.answer("Шаг 1 из 4. Выбери объект:", reply_markup=objects_keyboard(objects))


@router.message(AddExpense.choosing_object)
async def expense_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    company_id = await get_active_company(message)
    membership = await get_membership(message.from_user.id, company_id)
    name = message.text.replace("🏗 ", "", 1).strip()
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Такой объект не найден.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(AddExpense.entering_amount)
    await message.answer("Введи сумму расхода.", reply_markup=cancel_keyboard())


@router.message(AddExpense.entering_amount)
async def expense_amount_entered(message: Message, state: FSMContext):
    try:
        amount = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи положительную сумму числом.")
        return
    await state.update_data(amount=amount)
    await state.set_state(AddExpense.choosing_category)
    await message.answer("Выбери вид расхода:", reply_markup=categories_keyboard())


@router.message(AddExpense.choosing_category)
async def expense_category_selected(message: Message, state: FSMContext):
    if message.text not in CATEGORIES:
        await message.answer("Выбери категорию кнопкой.")
        return
    await state.update_data(category=message.text)
    await state.set_state(AddExpense.entering_note)
    await message.answer("На что потратил деньги?", reply_markup=cancel_keyboard())


@router.message(AddExpense.entering_note)
async def expense_note_entered(message: Message, state: FSMContext):
    note = message.text.strip()
    if len(note) < 2:
        await message.answer("Напиши короткое описание траты.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO expenses (object_id, amount, category, note, created_by) VALUES ($1, $2, $3, $4, $5)",
            data["object_id"], data["amount"], data["category"], note, message.from_user.id
        )
    await state.clear()
    company_id = await get_active_company(message)
    membership = await get_membership(message.from_user.id, company_id)
    await message.answer(
        "✅ <b>Расход добавлен</b>\n\n"
        f"🏗 {data['object_name']}\n💰 {data['amount']:,.0f} ₽\n📌 {data['category']}\n📝 {note}",
        parse_mode="HTML", reply_markup=main_keyboard_for_role(membership["role"])
    )


# ---------------- Отчёт ----------------

@router.message(F.text == "📊 Отчёт", StateFilter(None))
async def report(message: Message):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    if not objects:
        await message.answer("Пока нет объектов для отчёта.")
        return
    report_selection[message.from_user.id] = set()
    await message.answer("Выбери объекты для отчёта:", reply_markup=build_report_keyboard(objects, set()))


@router.callback_query(F.data.startswith("report_toggle:"))
async def report_toggle(callback: CallbackQuery):
    object_id = int(callback.data.split(":")[1])
    selected = report_selection.setdefault(callback.from_user.id, set())
    selected.symmetric_difference_update({object_id})
    company_id = await get_active_company(callback)
    membership = await get_membership(callback.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, callback.from_user.id, membership["role"])
    await callback.message.edit_reply_markup(reply_markup=build_report_keyboard(objects, selected))
    await callback.answer()


@router.callback_query(F.data == "report_select_all")
async def report_select_all(callback: CallbackQuery):
    company_id = await get_active_company(callback)
    membership = await get_membership(callback.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, callback.from_user.id, membership["role"])
    report_selection[callback.from_user.id] = {item["id"] for item in objects}
    await callback.message.edit_reply_markup(reply_markup=build_report_keyboard(objects, report_selection[callback.from_user.id]))
    await callback.answer("Выбраны все объекты")


@router.callback_query(F.data == "report_cancel")
async def report_cancel(callback: CallbackQuery):
    report_selection.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отчёт отменён.")
    await callback.answer()


@router.callback_query(F.data == "report_show")
async def report_show(callback: CallbackQuery):
    selected = report_selection.get(callback.from_user.id, set())
    if not selected:
        await callback.answer("Сначала выбери хотя бы один объект.", show_alert=True)
        return
    company_id = await get_active_company(callback)
    membership = await get_membership(callback.from_user.id, company_id)
    await callback.message.edit_text(
        await build_report_text(company_id, callback.from_user.id, membership["role"], selected), parse_mode="HTML"
    )
    report_selection.pop(callback.from_user.id, None)
    await callback.answer()


# ---------------- Настройка объектов ----------------

@router.message(F.text == "⚙️ Настроить объект", StateFilter(None))
async def configure_object(message: Message, state: FSMContext):
    company_id = await get_active_company(message)
    if not company_id:
        await send_no_company_message(message)
        return
    membership = await get_membership(message.from_user.id, company_id)
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    if not objects:
        await message.answer("Нет доступных объектов.")
        return
    await state.set_state(EditObject.choosing_object)
    await message.answer("Выбери объект для изменения:", reply_markup=objects_keyboard(objects))


@router.message(EditObject.choosing_object)
async def edit_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой.")
        return
    company_id = await get_active_company(message)
    membership = await get_membership(message.from_user.id, company_id)
    name = message.text.replace("🏗 ", "", 1).strip()
    objects = await get_objects_for_user(company_id, message.from_user.id, membership["role"])
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Такой объект не найден.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"], role=membership["role"])
    await state.set_state(EditObject.choosing_field)
    await message.answer(f"Объект: <b>{selected['name']}</b>\nЧто изменить?", parse_mode="HTML", reply_markup=object_fields_keyboard(membership["role"]))


@router.message(EditObject.choosing_field)
async def edit_field_selected(message: Message, state: FSMContext):
    data = await state.get_data()
    role = data["role"]
    field_map = {
        "💵 Изменить аванс": ("advance_amount", "Введи новый аванс числом. Можно 0."),
        "📅 Изменить дату старта": ("start_date", "Введи дату старта в формате ДД.ММ.ГГГГ."),
        "⏰ Изменить дедлайн": ("deadline", "Введи дедлайн в формате ДД.ММ.ГГГГ."),
    }
    if message.text == "👥 Управление доступом" and role == ROLE_OWNER:
        company_id = await get_active_company(message)
        async with db_pool.acquire() as conn:
            foremen = await conn.fetch("SELECT telegram_id, name FROM company_members WHERE company_id = $1 AND role = $2", company_id, ROLE_FOREMAN)
            assigned = await conn.fetch("SELECT telegram_id FROM object_members WHERE object_id = $1", data["object_id"])
        if not foremen:
            await message.answer("В компании пока нет прорабов.")
            return
        assigned_ids = {row["telegram_id"] for row in assigned}
        builder = InlineKeyboardBuilder()
        for foreman in foremen:
            mark = "☑️" if foreman["telegram_id"] in assigned_ids else "⬜"
            builder.button(text=f"{mark} {foreman['name'] or foreman['telegram_id']}", callback_data=f"member_toggle:{data['object_id']}:{foreman['telegram_id']}")
        builder.adjust(1)
        builder.row(InlineKeyboardButton(text="✅ Готово", callback_data="member_done"))
        await message.answer("Отметь прорабов с доступом к объекту:", reply_markup=builder.as_markup())
        return
    if message.text == "📦 Изменить учёт материалов" and role == ROLE_OWNER:
        await state.set_state(EditObject.choosing_materials)
        await message.answer("Выбери новый вариант:", reply_markup=materials_keyboard())
        return
    if message.text == "📈 Изменить наценку на материалы" and role == ROLE_OWNER:
        await state.set_state(EditObject.entering_markup)
        await message.answer("Введи новую наценку в процентах.", reply_markup=cancel_keyboard())
        return
    if message.text == "📌 Изменить статус":
        await state.set_state(EditObject.choosing_status)
        await message.answer("Выбери новый статус:", reply_markup=status_keyboard())
        return
    if message.text not in field_map or role != ROLE_OWNER:
        await message.answer("Выбери пункт кнопкой.")
        return
    field, prompt = field_map[message.text]
    await state.update_data(field=field)
    await state.set_state(EditObject.entering_value)
    await message.answer(prompt, reply_markup=cancel_keyboard())


@router.callback_query(F.data.startswith("member_toggle:"))
async def member_toggle(callback: CallbackQuery, bot: Bot):
    _, object_id_text, telegram_id_text = callback.data.split(":")
    object_id = int(object_id_text)
    telegram_id = int(telegram_id_text)

    async with db_pool.acquire() as conn:
        exists = await conn.fetchrow(
            """
            SELECT id
            FROM object_members
            WHERE object_id = $1 AND telegram_id = $2
            """,
            object_id,
            telegram_id
        )

        object_row = await conn.fetchrow(
            """
            SELECT name, company_id
            FROM objects
            WHERE id = $1
            """,
            object_id
        )

        company_row = await conn.fetchrow(
            """
            SELECT name
            FROM companies
            WHERE id = $1
            """,
            object_row["company_id"]
        )

        if exists:
            await conn.execute(
                """
                DELETE FROM object_members
                WHERE object_id = $1 AND telegram_id = $2
                """,
                object_id,
                telegram_id
            )
            added = False
        else:
            await conn.execute(
                """
                INSERT INTO object_members (object_id, telegram_id)
                VALUES ($1, $2)
                """,
                object_id,
                telegram_id
            )
            added = True

        foremen = await conn.fetch(
            """
            SELECT telegram_id, name
            FROM company_members
            WHERE company_id = $1 AND role = $2
            """,
            object_row["company_id"],
            ROLE_FOREMAN
        )

        assigned = await conn.fetch(
            """
            SELECT telegram_id
            FROM object_members
            WHERE object_id = $1
            """,
            object_id
        )

    if added:
        notification_text = (
            "✅ <b>Тебя назначили на объект</b>\n\n"
            f"🏗 {object_row['name']}\n"
            f"🏢 {company_row['name']}"
        )
    else:
        notification_text = (
            "❌ <b>Тебя отключили от объекта</b>\n\n"
            f"🏗 {object_row['name']}\n"
            f"🏢 {company_row['name']}"
        )

    try:
        await bot.send_message(
            telegram_id,
            notification_text,
            parse_mode="HTML"
        )
    except Exception:
        pass

    assigned_ids = {row["telegram_id"] for row in assigned}

    builder = InlineKeyboardBuilder()

    for foreman in foremen:
        mark = "☑️" if foreman["telegram_id"] in assigned_ids else "⬜"
        foreman_name = foreman["name"] or str(foreman["telegram_id"])

        builder.button(
            text=f"{mark} {foreman_name}",
            callback_data=f"member_toggle:{object_id}:{foreman['telegram_id']}"
        )

    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(
            text="✅ Готово",
            callback_data="member_done"
        )
    )

    await callback.message.edit_reply_markup(
        reply_markup=builder.as_markup()
    )

    await callback.answer(
        "Уведомление отправлено" if added else "Доступ снят"
    )


@router.callback_query(F.data == "member_done")
async def member_done(callback: CallbackQuery):
    await callback.message.edit_text("✅ Доступ к объекту обновлён.")
    await callback.answer()


@router.message(EditObject.choosing_materials)
async def edit_materials_selected(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери вариант кнопкой.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET materials_included = $1 WHERE id = $2", message.text == MATERIALS_OPTIONS[0], data["object_id"])
    await state.clear()
    await message.answer("✅ Учёт материалов обновлён.", reply_markup=main_menu_owner())


@router.message(EditObject.choosing_status)
async def edit_status_selected(message: Message, state: FSMContext):
    if message.text not in STATUSES:
        await message.answer("Выбери статус кнопкой.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET status = $1 WHERE id = $2", message.text, data["object_id"])
    await state.clear()
    await message.answer("✅ Статус обновлён.", reply_markup=main_keyboard_for_role(data["role"]))


@router.message(EditObject.entering_markup)
async def edit_markup_entered(message: Message, state: FSMContext):
    try:
        markup = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи процент от 0 до 100.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE objects SET materials_markup_percent = $1 WHERE id = $2", markup, data["object_id"])
    await state.clear()
    await message.answer("✅ Наценка обновлена.", reply_markup=main_menu_owner())


@router.message(EditObject.entering_value)
async def edit_value_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    value = message.text.strip()
    if data["field"] == "advance_amount":
        try:
            value = parse_amount(value, allow_zero=True)
        except ValueError:
            await message.answer("Введи аванс числом, включая 0.")
            return
    elif data["field"] in ("start_date", "deadline") and not valid_date(value):
        await message.answer("Используй формат ДД.ММ.ГГГГ.")
        return
    async with db_pool.acquire() as conn:
        await conn.execute(f"UPDATE objects SET {data['field']} = $1 WHERE id = $2", value, data["object_id"])
    await state.clear()
    await message.answer("✅ Данные обновлены.", reply_markup=main_menu_owner())


# ---------------- Медиа и календарь ----------------

async def media_objects_for_user(user_id: int):
    company_id = active_company.get(user_id)
    if not company_id:
        companies = await get_user_companies(user_id)
        if len(companies) == 1:
            company_id = companies[0]["id"]
            active_company[user_id] = company_id
    if not company_id:
        return []
    membership = await get_membership(user_id, company_id)
    return await get_objects_for_user(company_id, user_id, membership["role"])


async def flush_media_album(user_id: int, media_group_id: str):
    key = (user_id, media_group_id)
    await asyncio.sleep(1.2)
    items = media_album_buffers.pop(key, [])
    media_album_tasks.pop(key, None)
    if not items:
        return
    pending_media_albums[user_id] = [{"file_id": x["file_id"], "media_type": x["media_type"]} for x in items]
    await bot_instance.send_message(
        items[0]["chat_id"], "Фото получены. К какому объекту относится этот альбом?",
        reply_markup=objects_keyboard(await media_objects_for_user(user_id))
    )


@router.message(F.photo | F.video, StateFilter(None))
async def media_received(message: Message, state: FSMContext):
    objects = await media_objects_for_user(message.from_user.id)
    if not objects:
        await send_no_company_message(message)
        return
    if message.photo:
        file_id, media_type = message.photo[-1].file_id, "photo"
    else:
        file_id, media_type = message.video.file_id, "video"
    if message.media_group_id:
        key = (message.from_user.id, message.media_group_id)
        media_album_buffers[key].append({"chat_id": message.chat.id, "file_id": file_id, "media_type": media_type})
        if key not in media_album_tasks:
            media_album_tasks[key] = asyncio.create_task(flush_media_album(*key))
        return
    pending_media_albums[message.from_user.id] = [{"file_id": file_id, "media_type": media_type}]
    await state.set_state(AddMedia.choosing_object)
    await message.answer("К какому объекту относится это фото/видео?", reply_markup=objects_keyboard(objects))


@router.message(AddMedia.choosing_object)
async def media_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return
    objects = await media_objects_for_user(message.from_user.id)
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Такой объект не найден или недоступен.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(AddMedia.entering_caption)
    await message.answer("Добавь общий комментарий к публикации или отправь «-».", reply_markup=cancel_keyboard())


@router.message(AddMedia.entering_caption)
@router.message(AddMedia.entering_caption)
async def media_caption_entered(message: Message, state: FSMContext):
    caption = message.text.strip()

    if caption == "-":
        caption = None

    data = await state.get_data()
    items = pending_media_albums.pop(message.from_user.id, None)

    if not data.get("object_id"):
        await state.clear()
        await message.answer(
            "Не выбран объект. Отправь фото или видео заново.",
            reply_markup=main_menu_foreman()
        )
        return

    if not items:
        await state.clear()
        await message.answer(
            "Не нашёл загруженное фото или альбом. "
            "Отправь его заново.",
            reply_markup=main_menu_foreman()
        )
        return

    try:
        async with db_pool.acquire() as conn:
            group_id = await conn.fetchval(
                """
                INSERT INTO media_groups
                    (object_id, uploaded_by, caption)
                VALUES ($1, $2, $3)
                RETURNING id
                """,
                data["object_id"],
                message.from_user.id,
                caption
            )

            for item in items:
                await conn.execute(
                    """
                    INSERT INTO media
                        (group_id, telegram_file_id, media_type)
                    VALUES ($1, $2, $3)
                    """,
                    group_id,
                    item["file_id"],
                    item["media_type"]
                )

        await state.clear()

        company_id = await get_active_company(message)
        membership = await get_membership(
            message.from_user.id,
            company_id
        )

        await message.answer(
            f"✅ Сохранено в объект «{data['object_name']}».\n"
            f"📸 Файлов: {len(items)}",
            reply_markup=main_keyboard_for_role(membership["role"])
        )

    except Exception:
        logging.exception("Ошибка сохранения медиа")

        await state.clear()

        await message.answer(
            "Произошла ошибка при сохранении фото. "
            "Попробуй отправить его ещё раз.",
            reply_markup=main_menu_foreman()
        )

@router.message(F.text == "🖼 Медиа объекта", StateFilter(None))
async def view_media_start(message: Message, state: FSMContext):
    objects = await media_objects_for_user(message.from_user.id)
    if not objects:
        await send_no_company_message(message)
        return
    await state.set_state(ViewMedia.choosing_object)
    await message.answer("Выбери объект:", reply_markup=objects_keyboard(objects))


@router.message(ViewMedia.choosing_object)
async def view_media_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return
    objects = await media_objects_for_user(message.from_user.id)
    name = message.text.replace("🏗 ", "", 1).strip()
    selected = next((item for item in objects if item["name"] == name), None)
    if not selected:
        await message.answer("Такой объект не найден или недоступен.")
        return
    await state.clear()
    await message.answer(
        f"🖼 <b>Дневник объекта</b>\n🏗 {selected['name']}\n\nВыбери период:",
        parse_mode="HTML", reply_markup=media_period_keyboard(selected["id"])
    )


def media_period_keyboard(object_id: int):
    builder = InlineKeyboardBuilder()
    builder.button(text="📅 Сегодня", callback_data=f"media_period:{object_id}:today")
    builder.button(text="📅 Вчера", callback_data=f"media_period:{object_id}:yesterday")
    builder.button(text="📅 Последние 7 дней", callback_data=f"media_period:{object_id}:7")
    builder.button(text="📅 Последние 30 дней", callback_data=f"media_period:{object_id}:30")
    builder.button(text="🗓 Выбрать дату", callback_data=f"media_calendar:{object_id}:0")
    builder.adjust(2)
    return builder.as_markup()


async def media_date_range(kind: str):
    today = date.today()
    if kind == "today":
        return today, today
    if kind == "yesterday":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    days = int(kind)
    return today - timedelta(days=days - 1), today


async def get_media_days(object_id: int, year: int, month: int) -> dict[int, int]:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT created_at::date AS media_date, COUNT(*) AS groups_count
            FROM media_groups
            WHERE object_id = $1
              AND EXTRACT(YEAR FROM created_at) = $2
              AND EXTRACT(MONTH FROM created_at) = $3
            GROUP BY created_at::date
            """, object_id, year, month
        )
    return {row["media_date"].day: int(row["groups_count"]) for row in rows}


async def send_media_groups_for_range(chat_id: int, object_id: int, start_date: date, end_date: date):
    async with db_pool.acquire() as conn:
        groups = await conn.fetch(
            """
            SELECT id, caption, created_at
            FROM media_groups
            WHERE object_id = $1 AND created_at::date BETWEEN $2 AND $3
            ORDER BY created_at DESC
            """, object_id, start_date, end_date
        )
        if not groups:
            return None
        total_files = 0
        for group in groups:
            files = await conn.fetch(
                "SELECT telegram_file_id, media_type FROM media WHERE group_id = $1 ORDER BY id",
                group["id"]
            )
            if not files:
                continue
            total_files += len(files)
            caption = group["created_at"].strftime("%d.%m.%Y %H:%M")
            if group["caption"]:
                caption += f"\n{html.escape(group['caption'])}"
            media = []
            for index, item in enumerate(files):
                item_caption = caption if index == 0 else None
                if item["media_type"] == "photo":
                    media.append(InputMediaPhoto(media=item["telegram_file_id"], caption=item_caption, parse_mode="HTML"))
                else:
                    media.append(InputMediaVideo(media=item["telegram_file_id"], caption=item_caption, parse_mode="HTML"))
            if len(media) == 1:
                if media[0].type == "photo":
                    await bot_instance.send_photo(chat_id, media[0].media, caption=caption, parse_mode="HTML")
                else:
                    await bot_instance.send_video(chat_id, media[0].media, caption=caption, parse_mode="HTML")
            else:
                for offset in range(0, len(media), 10):
                    await bot_instance.send_media_group(chat_id, media=media[offset:offset + 10])
        return len(groups), total_files


@router.callback_query(F.data.startswith("media_period:"))
async def media_period(callback: CallbackQuery):
    _, object_id, kind = callback.data.split(":")
    start_date, end_date = await media_date_range(kind)
    result = await send_media_groups_for_range(callback.message.chat.id, int(object_id), start_date, end_date)
    if not result:
        await callback.message.answer("За выбранный период публикаций нет.")
    else:
        await callback.message.answer(f"📊 Найдено публикаций: {result[0]}\n📷 Файлов: {result[1]}")
    await callback.answer()


MONTH_NAMES = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"
]


def month_shift(year: int, month: int, shift: int):
    index = year * 12 + month - 1 + shift
    return index // 12, index % 12 + 1


async def calendar_keyboard(object_id: int, year: int, month: int):
    counts = await get_media_days(object_id, year, month)
    builder = InlineKeyboardBuilder()
    prev_year, prev_month = month_shift(year, month, -1)
    next_year, next_month = month_shift(year, month, 1)
    builder.row(
        InlineKeyboardButton(text="◀️", callback_data=f"media_calendar:{object_id}:{prev_year}:{prev_month}"),
        InlineKeyboardButton(text=f"{MONTH_NAMES[month - 1]} {year}", callback_data="calendar_noop"),
        InlineKeyboardButton(text="▶️", callback_data=f"media_calendar:{object_id}:{next_year}:{next_month}"),
    )
    for label in ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]:
        builder.button(text=label, callback_data="calendar_noop")
    builder.adjust(7)

    first = date(year, month, 1)
    next_month_date = date(*month_shift(year, month, 1), 1)
    days_in_month = (next_month_date - first).days
    for _ in range(first.weekday()):
        builder.button(text="·", callback_data="calendar_noop")
    for day in range(1, days_in_month + 1):
        count = counts.get(day, 0)
        label = f"📸{day}" if count else str(day)
        builder.button(text=label, callback_data=f"media_day:{object_id}:{year:04d}-{month:02d}-{day:02d}")
    builder.adjust(7)
    builder.row(InlineKeyboardButton(text="⬅️ Назад к периодам", callback_data=f"media_back:{object_id}"))
    return builder.as_markup()


@router.callback_query(F.data.startswith("media_calendar:"))
async def media_calendar(callback: CallbackQuery):
    parts = callback.data.split(":")
    object_id = int(parts[1])
    if len(parts) == 3 and parts[2] == "0":
        today = date.today()
        year, month = today.year, today.month
    else:
        year, month = int(parts[2]), int(parts[3])
    await callback.message.edit_reply_markup(reply_markup=await calendar_keyboard(object_id, year, month))
    await callback.answer()


@router.callback_query(F.data.startswith("media_day:"))
async def media_day(callback: CallbackQuery):
    _, object_id, iso_date = callback.data.split(":")
    selected = date.fromisoformat(iso_date)
    result = await send_media_groups_for_range(callback.message.chat.id, int(object_id), selected, selected)
    if not result:
        await callback.message.answer(f"За {selected.strftime('%d.%m.%Y')} публикаций нет.")
    else:
        await callback.message.answer(f"📅 {selected.strftime('%d.%m.%Y')}\nПубликаций: {result[0]}\nФайлов: {result[1]}")
    await callback.answer()


@router.callback_query(F.data.startswith("media_back:"))
async def media_back(callback: CallbackQuery):
    object_id = int(callback.data.split(":")[1])
    await callback.message.edit_reply_markup(reply_markup=media_period_keyboard(object_id))
    await callback.answer()


@router.callback_query(F.data == "calendar_noop")
async def calendar_noop(callback: CallbackQuery):
    await callback.answer()


@router.message()
async def fallback(message: Message):
    company_id = await get_active_company(message)
    role = ROLE_FOREMAN
    if company_id:
        membership = await get_membership(message.from_user.id, company_id)
        if membership:
            role = membership["role"]
    await message.answer("Используй кнопки меню или нажми /start.", reply_markup=main_keyboard_for_role(role))


async def main():
    global bot_instance
    if not TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
    if not DATABASE_URL:
        raise RuntimeError("Не задана переменная окружения DATABASE_URL")
    await init_db()
    bot_instance = Bot(token=TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot_instance.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot_instance)


if __name__ == "__main__":
    asyncio.run(main())
