import asyncio
import logging
import os
from datetime import datetime

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")

router = Router()
db_pool: asyncpg.Pool | None = None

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

report_selection: dict[int, set[int]] = {}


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


async def init_db():
    global db_pool
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)

    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS objects (
                id SERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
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
            CREATE TABLE IF NOT EXISTS expenses (
                id SERIAL PRIMARY KEY,
                object_id INTEGER NOT NULL REFERENCES objects(id),
                amount NUMERIC NOT NULL,
                category TEXT NOT NULL,
                note TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)


def main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="➕ Новый объект")
    builder.button(text="📂 Мои объекты")
    builder.button(text="💸 Добавить расход")
    builder.button(text="📊 Отчёт")
    builder.button(text="⚙️ Настроить объект")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def cancel_keyboard():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⬅️ Отмена")]], resize_keyboard=True)


def skip_cancel_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⏭ Пропустить")], [KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


async def get_user_objects(user_id: int):
    async with db_pool.acquire() as conn:
        return await conn.fetch(
            """
            SELECT id, name, contract_amount, materials_included,
                   materials_markup_percent, advance_amount, start_date,
                   deadline, status
            FROM objects
            WHERE user_id = $1
            ORDER BY id DESC
            """,
            user_id
        )


def objects_keyboard(objects):
    buttons = [[KeyboardButton(text=f"🏗 {item['name']}")] for item in objects]
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def categories_keyboard():
    buttons = [[KeyboardButton(text=category)] for category in CATEGORIES]
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def materials_keyboard():
    buttons = [[KeyboardButton(text=option)] for option in MATERIALS_OPTIONS]
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def status_keyboard():
    buttons = [[KeyboardButton(text=status)] for status in STATUSES]
    buttons.append([KeyboardButton(text="⏭ Пропустить")])
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def extra_fields_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Заполнить дополнительные данные")],
            [KeyboardButton(text="⏭ Пропустить")],
            [KeyboardButton(text="⬅️ Отмена")]
        ],
        resize_keyboard=True
    )


def object_fields_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📦 Изменить учёт материалов")],
            [KeyboardButton(text="📈 Изменить наценку на материалы")],
            [KeyboardButton(text="💵 Изменить аванс")],
            [KeyboardButton(text="📅 Изменить дату старта")],
            [KeyboardButton(text="⏰ Изменить дедлайн")],
            [KeyboardButton(text="📌 Изменить статус")],
            [KeyboardButton(text="⬅️ Отмена")]
        ],
        resize_keyboard=True
    )


def parse_amount(value: str, allow_zero: bool = False) -> float:
    amount = float(value.replace(" ", "").replace(",", "."))
    if allow_zero and amount >= 0:
        return amount
    if not allow_zero and amount > 0:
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
    if materials_included:
        return "включены в договор"
    return f"отдельно, наценка {float(markup_percent):g}%"


def build_report_keyboard(objects, selected_ids: set[int]):
    builder = InlineKeyboardBuilder()

    for item in objects:
        mark = "☑️" if item["id"] in selected_ids else "⬜"
        builder.button(
            text=f"{mark} 🏗 {item['name']}",
            callback_data=f"report_toggle:{item['id']}"
        )

    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✅ Выбрать все", callback_data="report_select_all"))
    builder.row(InlineKeyboardButton(text="📊 Показать отчёт", callback_data="report_show"))
    builder.row(InlineKeyboardButton(text="⬅️ Отмена", callback_data="report_cancel"))
    return builder.as_markup()


async def build_report_text(user_id: int, object_ids: set[int]) -> str:
    objects = await get_user_objects(user_id)
    objects = [item for item in objects if item["id"] in object_ids]

    if not objects:
        return "Не выбрано ни одного объекта."

    text = "📊 <b>Отчёт по выбранным объектам</b>\n\n"

    async with db_pool.acquire() as conn:
        for item in objects:
            object_id = item["id"]
            contract_amount = float(item["contract_amount"])
            materials_included = item["materials_included"]
            markup_percent = float(item["materials_markup_percent"])
            advance = float(item["advance_amount"])

            expense_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1", object_id
            ))
            material_sum = float(await conn.fetchval(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = $1 AND category = $2",
                object_id, "🧱 Материалы"
            ))

            material_markup = material_sum * markup_percent / 100
            materials_billable = material_sum + material_markup if not materials_included else 0
            materials_margin = material_markup if not materials_included else 0
            contract_remaining = contract_amount - advance
            contract_expenses = expense_sum - material_sum if not materials_included else expense_sum
            forecast_profit = contract_amount - contract_expenses

            text += (
                f"<b>{item['name']}</b>\n"
                f"📌 {item['status']}\n"
                f"💰 Договор: {contract_amount:,.0f} ₽\n"
                f"💵 Аванс: {advance:,.0f} ₽\n"
                f"💳 Осталось получить по договору: {contract_remaining:,.0f} ₽\n"
                f"📦 Материалы: {'включены в договор' if materials_included else 'оплачиваются отдельно'}\n"
                f"🧱 Фактические материалы: {material_sum:,.0f} ₽\n"
                f"📈 Наценка: {markup_percent:g}% ({material_markup:,.0f} ₽)\n"
                f"🧾 Клиенту за материалы: {materials_billable:,.0f} ₽\n"
                f"📉 Расходы в договорной части: {contract_expenses:,.0f} ₽\n"
                f"💼 Маржа на материалах: {materials_margin:,.0f} ₽\n"
                f"<b>📊 Остаток по договорной части: {forecast_profit:,.0f} ₽</b>\n\n"
            )

    return text


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Привет! Я «Контроль прораба».\n\nПомогу вести объекты, расходы и быстро видеть прибыль.",
        reply_markup=main_keyboard()
    )


@router.message(F.text == "⬅️ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_keyboard())


@router.message(F.text == "➕ Новый объект", StateFilter(None))
async def new_object(message: Message, state: FSMContext):
    await state.set_state(AddObject.entering_name)
    await message.answer(
        "Шаг 1. Напиши название объекта.\n\nПример: <code>Квартира на Петроградке</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddObject.entering_name)
async def object_name_entered(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 2:
        await message.answer("Название слишком короткое. Напиши его ещё раз.")
        return
    await state.update_data(name=name)
    await state.set_state(AddObject.entering_contract_amount)
    await message.answer(
        f"Объект: <b>{name}</b>\n\nШаг 2. Напиши сумму договора или сметы.\nПример: <code>1850000</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddObject.entering_contract_amount)
async def object_contract_amount_entered(message: Message, state: FSMContext):
    try:
        contract_amount = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи сумму числом, например: <code>1850000</code>", parse_mode="HTML")
        return

    await state.update_data(contract_amount=contract_amount)
    await state.set_state(AddObject.choosing_materials)
    await message.answer(
        "Входят ли материалы в указанную сумму договора / сметы?\n\n"
        "Если материалы оплачиваются отдельно, бот будет считать их по фактической стоимости плюс наценка.",
        reply_markup=materials_keyboard()
    )


@router.message(AddObject.choosing_materials)
async def materials_choice(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери один из вариантов кнопкой.")
        return

    included = message.text == MATERIALS_OPTIONS[0]
    await state.update_data(materials_included=included)

    if included:
        await state.update_data(materials_markup_percent=0)
        await state.set_state(AddObject.choosing_extra_fields)
        await message.answer(
            "Материалы включены в договор.\n\nХочешь заполнить дополнительные поля?",
            reply_markup=extra_fields_keyboard()
        )
        return

    await state.set_state(AddObject.entering_markup)
    await message.answer(
        "Укажи наценку на материалы по умолчанию для этого объекта, в процентах.\n\n"
        "Например, введи <code>15</code>. Если наценки нет, введи <code>0</code>.",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddObject.entering_markup)
async def object_markup_entered(message: Message, state: FSMContext):
    try:
        markup = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи процент от 0 до 100, например <code>15</code>.", parse_mode="HTML")
        return

    await state.update_data(materials_markup_percent=markup)
    await state.set_state(AddObject.choosing_extra_fields)
    await message.answer(
        f"Наценка на материалы по умолчанию: <b>{markup:g}%</b>.\n\nХочешь заполнить дополнительные поля?",
        parse_mode="HTML",
        reply_markup=extra_fields_keyboard()
    )


@router.message(AddObject.choosing_extra_fields)
async def extra_fields_choice(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await save_new_object(message, state)
        return
    if message.text != "✅ Заполнить дополнительные данные":
        await message.answer("Выбери кнопку: заполнить данные или пропустить.")
        return

    await state.set_state(AddObject.entering_advance)
    await message.answer(
        "Укажи полученный аванс от клиента.\nЕсли аванса не было, введи <code>0</code> или нажми «⏭ Пропустить».",
        parse_mode="HTML",
        reply_markup=skip_cancel_keyboard()
    )


@router.message(AddObject.entering_advance)
async def object_advance_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(advance_amount=0)
    else:
        try:
            advance = parse_amount(message.text, allow_zero=True)
            await state.update_data(advance_amount=advance)
        except ValueError:
            await message.answer("Введи аванс числом, включая 0, или нажми «⏭ Пропустить».")
            return

    await state.set_state(AddObject.entering_start_date)
    await message.answer(
        "Укажи дату старта в формате <code>ДД.ММ.ГГГГ</code>.\nНапример: <code>22.08.2026</code>",
        parse_mode="HTML",
        reply_markup=skip_cancel_keyboard()
    )


@router.message(AddObject.entering_start_date)
async def object_start_date_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(start_date=None)
    elif valid_date(message.text.strip()):
        await state.update_data(start_date=message.text.strip())
    else:
        await message.answer("Используй формат <code>ДД.ММ.ГГГГ</code> или нажми «⏭ Пропустить».", parse_mode="HTML")
        return

    await state.set_state(AddObject.entering_deadline)
    await message.answer(
        "Укажи дедлайн в формате <code>ДД.ММ.ГГГГ</code>.\nНапример: <code>30.11.2026</code>",
        parse_mode="HTML",
        reply_markup=skip_cancel_keyboard()
    )


@router.message(AddObject.entering_deadline)
async def object_deadline_entered(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(deadline=None)
    elif valid_date(message.text.strip()):
        await state.update_data(deadline=message.text.strip())
    else:
        await message.answer("Используй формат <code>ДД.ММ.ГГГГ</code> или нажми «⏭ Пропустить».", parse_mode="HTML")
        return

    await state.set_state(AddObject.choosing_status)
    await message.answer("Выбери текущий статус объекта или пропусти этот шаг:", reply_markup=status_keyboard())


@router.message(AddObject.choosing_status)
async def object_status_selected(message: Message, state: FSMContext):
    if message.text == "⏭ Пропустить":
        await state.update_data(status="📝 Планируется")
    elif message.text in STATUSES:
        await state.update_data(status=message.text)
    else:
        await message.answer("Выбери статус кнопкой или нажми «⏭ Пропустить».")
        return
    await save_new_object(message, state)


async def save_new_object(message: Message, state: FSMContext):
    data = await state.get_data()

    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO objects
            (user_id, name, contract_amount, materials_included, materials_markup_percent,
             advance_amount, start_date, deadline, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            message.from_user.id,
            data["name"],
            data["contract_amount"],
            data.get("materials_included", True),
            data.get("materials_markup_percent", 0),
            data.get("advance_amount", 0),
            data.get("start_date"),
            data.get("deadline"),
            data.get("status", "📝 Планируется"),
        )

    await state.clear()
    await message.answer(
        "✅ <b>Объект добавлен</b>\n\n"
        f"🏗 Название: {data['name']}\n"
        f"💰 Договор / смета: {data['contract_amount']:,.0f} ₽\n"
        f"📦 Материалы: {materials_markup_text(data.get('materials_included', True), data.get('materials_markup_percent', 0))}\n"
        f"💵 Полученный аванс: {data.get('advance_amount', 0):,.0f} ₽\n"
        f"📅 Старт: {format_optional(data.get('start_date'))}\n"
        f"⏰ Дедлайн: {format_optional(data.get('deadline'))}\n"
        f"📌 Статус: {data.get('status', '📝 Планируется')}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@router.message(F.text == "📂 Мои объекты", StateFilter(None))
async def objects_list(message: Message):
    objects = await get_user_objects(message.from_user.id)
    if not objects:
        await message.answer("Объектов пока нет. Нажми «➕ Новый объект».")
        return

    text = "📂 <b>Мои объекты</b>\n\n"
    for item in objects:
        text += (
            f"🏗 <b>{item['name']}</b>\n"
            f"💰 Договор: {item['contract_amount']:,.0f} ₽\n"
            f"📦 Материалы: {materials_markup_text(item['materials_included'], item['materials_markup_percent'])}\n"
            f"💵 Аванс: {item['advance_amount']:,.0f} ₽\n"
            f"📅 Старт: {format_optional(item['start_date'])}\n"
            f"⏰ Дедлайн: {format_optional(item['deadline'])}\n"
            f"📌 Статус: {item['status']}\n\n"
        )
    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "💸 Добавить расход", StateFilter(None))
async def add_expense(message: Message, state: FSMContext):
    objects = await get_user_objects(message.from_user.id)
    if not objects:
        await message.answer("Сначала добавь хотя бы один объект.")
        return
    await state.set_state(AddExpense.choosing_object)
    await message.answer("Шаг 1 из 4. Выбери объект:", reply_markup=objects_keyboard(objects))


@router.message(AddExpense.choosing_object)
async def expense_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return

    object_name = message.text.replace("🏗 ", "", 1).strip()
    objects = await get_user_objects(message.from_user.id)
    selected = next((item for item in objects if item["name"] == object_name), None)
    if not selected:
        await message.answer("Такой объект не найден. Выбери его ещё раз.")
        return

    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(AddExpense.entering_amount)
    await message.answer(
        f"Объект: <b>{selected['name']}</b>\n\nНапиши фактическую сумму расхода, например <code>48500</code>.",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddExpense.entering_amount)
async def expense_amount_entered(message: Message, state: FSMContext):
    try:
        amount = parse_amount(message.text)
    except ValueError:
        await message.answer("Введи положительную сумму числом, например <code>48500</code>.", parse_mode="HTML")
        return
    await state.update_data(amount=amount)
    await state.set_state(AddExpense.choosing_category)
    await message.answer("Шаг 3 из 4. Выбери вид расхода:", reply_markup=categories_keyboard())


@router.message(AddExpense.choosing_category)
async def expense_category_selected(message: Message, state: FSMContext):
    if message.text not in CATEGORIES:
        await message.answer("Выбери категорию кнопкой или нажми «⬅️ Отмена».")
        return
    await state.update_data(category=message.text)
    await state.set_state(AddExpense.entering_note)
    await message.answer(
        "Напиши, на что потратил деньги.\nНапример: <code>Плиточный клей и затирка</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddExpense.entering_note)
async def expense_note_entered(message: Message, state: FSMContext):
    note = message.text.strip()
    if len(note) < 2:
        await message.answer("Напиши короткое описание траты.")
        return

    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO expenses (object_id, amount, category, note)
            VALUES ($1, $2, $3, $4)
            """,
            data["object_id"], data["amount"], data["category"], note
        )

    await state.clear()
    await message.answer(
        "✅ <b>Расход добавлен</b>\n\n"
        f"🏗 Объект: {data['object_name']}\n"
        f"💰 Фактическая сумма: {data['amount']:,.0f} ₽\n"
        f"📌 Категория: {data['category']}\n"
        f"📝 На что: {note}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@router.message(F.text == "📊 Отчёт", StateFilter(None))
async def report(message: Message):
    objects = await get_user_objects(message.from_user.id)
    if not objects:
        await message.answer("Пока нет объектов для отчёта.")
        return

    report_selection[message.from_user.id] = set()

    await message.answer(
        "Выбери объекты, по которым нужен отчёт:",
        reply_markup=build_report_keyboard(objects, report_selection[message.from_user.id])
    )


@router.callback_query(F.data.startswith("report_toggle:"))
async def report_toggle(callback: CallbackQuery):
    object_id = int(callback.data.split(":")[1])
    user_id = callback.from_user.id
    selected = report_selection.setdefault(user_id, set())

    if object_id in selected:
        selected.discard(object_id)
    else:
        selected.add(object_id)

    objects = await get_user_objects(user_id)
    await callback.message.edit_reply_markup(reply_markup=build_report_keyboard(objects, selected))
    await callback.answer()


@router.callback_query(F.data == "report_select_all")
async def report_select_all(callback: CallbackQuery):
    user_id = callback.from_user.id
    objects = await get_user_objects(user_id)
    report_selection[user_id] = {item["id"] for item in objects}

    await callback.message.edit_reply_markup(
        reply_markup=build_report_keyboard(objects, report_selection[user_id])
    )
    await callback.answer("Выбраны все объекты")


@router.callback_query(F.data == "report_cancel")
async def report_cancel(callback: CallbackQuery):
    report_selection.pop(callback.from_user.id, None)
    await callback.message.edit_text("Отчёт отменён.")
    await callback.answer()


@router.callback_query(F.data == "report_show")
async def report_show(callback: CallbackQuery):
    user_id = callback.from_user.id
    selected = report_selection.get(user_id, set())

    if not selected:
        await callback.answer("Сначала выбери хотя бы один объект.", show_alert=True)
        return

    text = await build_report_text(user_id, selected)
    await callback.message.edit_text(text, parse_mode="HTML")
    report_selection.pop(user_id, None)
    await callback.answer()


@router.message(F.text == "⚙️ Настроить объект", StateFilter(None))
async def configure_object(message: Message, state: FSMContext):
    objects = await get_user_objects(message.from_user.id)
    if not objects:
        await message.answer("Сначала добавь объект.")
        return
    await state.set_state(EditObject.choosing_object)
    await message.answer("Выбери объект для изменения:", reply_markup=objects_keyboard(objects))


@router.message(EditObject.choosing_object)
async def edit_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return
    object_name = message.text.replace("🏗 ", "", 1).strip()
    objects = await get_user_objects(message.from_user.id)
    selected = next((item for item in objects if item["name"] == object_name), None)
    if not selected:
        await message.answer("Такой объект не найден.")
        return
    await state.update_data(object_id=selected["id"], object_name=selected["name"])
    await state.set_state(EditObject.choosing_field)
    await message.answer(
        f"Объект: <b>{selected['name']}</b>\nЧто изменить?",
        parse_mode="HTML",
        reply_markup=object_fields_keyboard()
    )


@router.message(EditObject.choosing_field)
async def edit_field_selected(message: Message, state: FSMContext):
    field_map = {
        "💵 Изменить аванс": ("advance_amount", "Введи новый полученный аванс числом. Можно указать 0."),
        "📅 Изменить дату старта": ("start_date", "Введи дату старта в формате ДД.ММ.ГГГГ."),
        "⏰ Изменить дедлайн": ("deadline", "Введи дедлайн в формате ДД.ММ.ГГГГ."),
    }
    if message.text == "📦 Изменить учёт материалов":
        await state.set_state(EditObject.choosing_materials)
        await message.answer("Выбери новый вариант учёта материалов:", reply_markup=materials_keyboard())
        return
    if message.text == "📈 Изменить наценку на материалы":
        await state.set_state(EditObject.entering_markup)
        await message.answer("Введи новую наценку на материалы в процентах. Можно указать 0.", reply_markup=cancel_keyboard())
        return
    if message.text == "📌 Изменить статус":
        await state.set_state(EditObject.choosing_status)
        await message.answer("Выбери новый статус:", reply_markup=status_keyboard())
        return
    if message.text not in field_map:
        await message.answer("Выбери поле кнопкой или нажми «⬅️ Отмена».")
        return
    field, prompt = field_map[message.text]
    await state.update_data(field=field)
    await state.set_state(EditObject.entering_value)
    await message.answer(prompt, reply_markup=cancel_keyboard())


@router.message(EditObject.choosing_materials)
async def edit_materials_selected(message: Message, state: FSMContext):
    if message.text not in MATERIALS_OPTIONS:
        await message.answer("Выбери один из вариантов кнопкой.")
        return
    included = message.text == MATERIALS_OPTIONS[0]
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE objects SET materials_included = $1 WHERE id = $2 AND user_id = $3",
            included, data["object_id"], message.from_user.id
        )
    await state.clear()
    await message.answer("✅ Учёт материалов обновлён.", reply_markup=main_keyboard())


@router.message(EditObject.choosing_status)
async def edit_status_selected(message: Message, state: FSMContext):
    if message.text not in STATUSES:
        await message.answer("Выбери статус кнопкой или нажми «⬅️ Отмена».")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE objects SET status = $1 WHERE id = $2 AND user_id = $3",
            message.text, data["object_id"], message.from_user.id
        )
    await state.clear()
    await message.answer("✅ Статус обновлён.", reply_markup=main_keyboard())


@router.message(EditObject.entering_markup)
async def edit_markup_entered(message: Message, state: FSMContext):
    try:
        markup = parse_percent(message.text)
    except ValueError:
        await message.answer("Введи процент от 0 до 100, например 15 или 0.")
        return
    data = await state.get_data()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE objects SET materials_markup_percent = $1 WHERE id = $2 AND user_id = $3",
            markup, data["object_id"], message.from_user.id
        )
    await state.clear()
    await message.answer("✅ Наценка на материалы обновлена.", reply_markup=main_keyboard())


@router.message(EditObject.entering_value)
async def edit_value_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    field = data["field"]
    value = message.text.strip()

    if field == "advance_amount":
        try:
            value = parse_amount(value, allow_zero=True)
        except ValueError:
            await message.answer("Введи аванс числом, включая 0.")
            return
    elif field in ("start_date", "deadline") and not valid_date(value):
        await message.answer("Используй формат ДД.ММ.ГГГГ.")
        return

    async with db_pool.acquire() as conn:
        await conn.execute(
            f"UPDATE objects SET {field} = $1 WHERE id = $2 AND user_id = $3",
            value, data["object_id"], message.from_user.id
        )
    await state.clear()
    await message.answer("✅ Данные объекта обновлены.", reply_markup=main_keyboard())


@router.message()
async def fallback(message: Message):
    await message.answer("Используй кнопки меню или нажми /start, чтобы начать заново.", reply_markup=main_keyboard())


async def main():
    if not TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
    if not DATABASE_URL:
        raise RuntimeError("Не задана переменная окружения DATABASE_URL")

    await init_db()

    bot = Bot(token=TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
