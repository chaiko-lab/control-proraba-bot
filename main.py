import asyncio
import logging
import os
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.keyboard import ReplyKeyboardBuilder

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH", "construction_bot.db")

router = Router()

CATEGORIES = [
    "🧱 Материалы",
    "👷 Работа / бригада",
    "🚚 Доставка",
    "🛠 Инструмент и аренда",
    "📄 Документы и услуги",
    "🧾 Прочее",
]


class AddExpense(StatesGroup):
    choosing_object = State()
    entering_amount = State()
    choosing_category = State()
    entering_note = State()


class AddObject(StatesGroup):
    entering_name = State()
    entering_contract_amount = State()


def get_connection():
    return sqlite3.connect(DB_PATH)


def init_db():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                contract_amount REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                object_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (object_id) REFERENCES objects(id)
            )
        """)


def main_keyboard():
    builder = ReplyKeyboardBuilder()
    builder.button(text="➕ Новый объект")
    builder.button(text="📂 Мои объекты")
    builder.button(text="💸 Добавить расход")
    builder.button(text="📊 Отчёт")
    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


def cancel_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ Отмена")]],
        resize_keyboard=True
    )


def user_objects(user_id: int):
    with get_connection() as conn:
        return conn.execute(
            "SELECT id, name, contract_amount FROM objects WHERE user_id = ? ORDER BY id DESC",
            (user_id,)
        ).fetchall()


def objects_keyboard(objects):
    buttons = [[KeyboardButton(text=f"🏗 {name}")] for _, name, _ in objects]
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def categories_keyboard():
    buttons = [[KeyboardButton(text=category)] for category in CATEGORIES]
    buttons.append([KeyboardButton(text="⬅️ Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        "Привет! Я «Контроль прораба».\n\n"
        "Помогу вести объекты, расходы и быстро видеть прибыль.",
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
        "Шаг 1 из 2. Напиши название объекта.\n\n"
        "Пример: <code>Квартира на Петроградке</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddObject.entering_name)
async def object_name_entered(message: Message, state: FSMContext):
    name = message.text.strip()

    if len(name) < 2:
        await message.answer("Название слишком короткое. Напиши название объекта ещё раз.")
        return

    await state.update_data(name=name)
    await state.set_state(AddObject.entering_contract_amount)

    await message.answer(
        f"Шаг 2 из 2. Объект: <b>{name}</b>\n\n"
        "Напиши сумму договора или сметы.\n"
        "Пример: <code>1850000</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddObject.entering_contract_amount)
async def object_contract_amount_entered(message: Message, state: FSMContext):
    try:
        contract_amount = float(message.text.replace(" ", "").replace(",", "."))

        if contract_amount <= 0:
            raise ValueError

        data = await state.get_data()
        name = data["name"]

        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO objects (user_id, name, contract_amount, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    message.from_user.id,
                    name,
                    contract_amount,
                    datetime.now().isoformat()
                )
            )

        await state.clear()

        await message.answer(
            "✅ <b>Объект добавлен</b>\n\n"
            f"🏗 Название: {name}\n"
            f"💰 Договор / смета: {contract_amount:,.0f} ₽",
            parse_mode="HTML",
            reply_markup=main_keyboard()
        )

    except ValueError:
        await message.answer(
            "Введи сумму числом, например: <code>1850000</code>",
            parse_mode="HTML"
        )


@router.message(F.text == "📂 Мои объекты", StateFilter(None))
async def objects_list(message: Message):
    objects = user_objects(message.from_user.id)

    if not objects:
        await message.answer("Объектов пока нет. Нажми «➕ Новый объект».")
        return

    text = "📂 <b>Мои объекты</b>\n\n"

    for _, name, contract_amount in objects:
        text += f"🏗 <b>{name}</b>\nДоговор: {contract_amount:,.0f} ₽\n\n"

    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "💸 Добавить расход", StateFilter(None))
async def add_expense(message: Message, state: FSMContext):
    objects = user_objects(message.from_user.id)

    if not objects:
        await message.answer("Сначала добавь хотя бы один объект.")
        return

    await state.set_state(AddExpense.choosing_object)

    await message.answer(
        "Шаг 1 из 4. Выбери объект:",
        reply_markup=objects_keyboard(objects)
    )


@router.message(AddExpense.choosing_object)
async def expense_object_selected(message: Message, state: FSMContext):
    if not message.text.startswith("🏗 "):
        await message.answer("Выбери объект кнопкой или нажми «⬅️ Отмена».")
        return

    object_name = message.text.replace("🏗 ", "", 1).strip()
    objects = user_objects(message.from_user.id)
    selected = next((item for item in objects if item[1] == object_name), None)

    if not selected:
        await message.answer("Такой объект не найден. Выбери объект из списка.")
        return

    await state.update_data(object_id=selected[0], object_name=selected[1])
    await state.set_state(AddExpense.entering_amount)

    await message.answer(
        f"Шаг 2 из 4. Объект: <b>{selected[1]}</b>\n\n"
        "Напиши сумму расхода, например:\n"
        "<code>48500</code>",
        parse_mode="HTML",
        reply_markup=cancel_keyboard()
    )


@router.message(AddExpense.entering_amount)
async def expense_amount_entered(message: Message, state: FSMContext):
    try:
        amount = float(message.text.replace(" ", "").replace(",", "."))

        if amount <= 0:
            raise ValueError

        await state.update_data(amount=amount)
        await state.set_state(AddExpense.choosing_category)

        await message.answer(
            "Шаг 3 из 4. Выбери вид расхода:",
            reply_markup=categories_keyboard()
        )

    except ValueError:
        await message.answer("Введи сумму числом, например: <code>48500</code>", parse_mode="HTML")


@router.message(AddExpense.choosing_category)
async def expense_category_selected(message: Message, state: FSMContext):
    if message.text not in CATEGORIES:
        await message.answer("Выбери вид расхода кнопкой или нажми «⬅️ Отмена».")
        return

    await state.update_data(category=message.text)
    await state.set_state(AddExpense.entering_note)

    await message.answer(
        f"Шаг 4 из 4. Категория: <b>{message.text}</b>\n\n"
        "Напиши, на что потратил деньги.\n"
        "Пример: <code>Плиточный клей, затирка и крестики</code>",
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

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO expenses (object_id, amount, category, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                data["object_id"],
                data["amount"],
                data["category"],
                note,
                datetime.now().isoformat()
            )
        )

    await state.clear()

    await message.answer(
        "✅ <b>Расход добавлен</b>\n\n"
        f"🏗 Объект: {data['object_name']}\n"
        f"💰 Сумма: {data['amount']:,.0f} ₽\n"
        f"📌 Категория: {data['category']}\n"
        f"📝 На что: {note}",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )


@router.message(F.text == "📊 Отчёт", StateFilter(None))
async def report(message: Message):
    objects = user_objects(message.from_user.id)

    if not objects:
        await message.answer("Пока нет объектов для отчёта.")
        return

    text = "📊 <b>Отчёт по объектам</b>\n\n"

    with get_connection() as conn:
        for object_id, name, contract_amount in objects:
            expense_sum = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE object_id = ?",
                (object_id,)
            ).fetchone()[0]

            forecast_profit = contract_amount - expense_sum

            text += (
                f"<b>{name}</b>\n"
                f"Договор: {contract_amount:,.0f} ₽\n"
                f"Расходы: {expense_sum:,.0f} ₽\n"
                f"Остаток / прогноз: {forecast_profit:,.0f} ₽\n\n"
            )

    await message.answer(text, parse_mode="HTML")


@router.message()
async def fallback(message: Message):
    await message.answer(
        "Используй кнопки меню или нажми /start, чтобы начать заново.",
        reply_markup=main_keyboard()
    )


async def main():
    if not TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

    init_db()
    bot = Bot(token=TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
