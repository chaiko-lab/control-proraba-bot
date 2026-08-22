import asyncio
import logging
import os
import sqlite3
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from aiogram.utils.keyboard import ReplyKeyboardBuilder

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH", "construction_bot.db")

router = Router()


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


def user_objects(user_id: int):
    with get_connection() as conn:
        return conn.execute(
            "SELECT id, name, contract_amount FROM objects WHERE user_id = ? ORDER BY id DESC",
            (user_id,)
        ).fetchall()


@router.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! Я «Контроль прораба».\n\n"
        "Помогу вести объекты, расходы и быстро видеть прибыль.\n"
        "Начни с добавления первого объекта.",
        reply_markup=main_keyboard()
    )


@router.message(F.text == "➕ Новый объект")
async def new_object_help(message: Message):
    await message.answer(
        "Отправь объект одной строкой в формате:\n\n"
        "<code>Название объекта | Сумма договора</code>\n\n"
        "Пример:\n"
        "<code>Квартира на Петроградке | 1850000</code>",
        parse_mode="HTML"
    )


@router.message(F.text == "📂 Мои объекты")
async def objects_list(message: Message):
    objects = user_objects(message.from_user.id)

    if not objects:
        await message.answer("Объектов пока нет. Нажми «➕ Новый объект».")
        return

    text = "📂 <b>Мои объекты</b>\n\n"
    for object_id, name, contract_amount in objects:
        text += f"#{object_id} — {name}\nДоговор: {contract_amount:,.0f} ₽\n\n"

    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "💸 Добавить расход")
async def expense_help(message: Message):
    objects = user_objects(message.from_user.id)

    if not objects:
        await message.answer("Сначала добавь хотя бы один объект.")
        return

    objects_text = "\n".join([f"#{item[0]} — {item[1]}" for item in objects])

    await message.answer(
        f"Выбери ID объекта:\n{objects_text}\n\n"
        "Затем отправь расход одной строкой:\n\n"
        "<code>ID объекта | Сумма | Категория | Комментарий</code>\n\n"
        "Пример:\n"
        "<code>1 | 48500 | Материалы | Плиточный клей и затирка</code>",
        parse_mode="HTML"
    )


@router.message(F.text == "📊 Отчёт")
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


@router.message(F.text)
async def process_input(message: Message):
    text = message.text.strip()

    if "|" not in text:
        await message.answer("Используй кнопки меню или отправь данные в формате с символом |.")
        return

    parts = [part.strip() for part in text.split("|")]

    try:
        if len(parts) == 2:
            name, contract_amount = parts
            contract_amount = float(contract_amount.replace(" ", "").replace(",", "."))

            with get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO objects (user_id, name, contract_amount, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (message.from_user.id, name, contract_amount, datetime.now().isoformat())
                )

            await message.answer(f"✅ Объект «{name}» добавлен.", reply_markup=main_keyboard())
            return

        if len(parts) == 4:
            object_id, amount, category, note = parts
            object_id = int(object_id)
            amount = float(amount.replace(" ", "").replace(",", "."))

            with get_connection() as conn:
                object_exists = conn.execute(
                    "SELECT id FROM objects WHERE id = ? AND user_id = ?",
                    (object_id, message.from_user.id)
                ).fetchone()

                if not object_exists:
                    await message.answer("Объект с таким ID не найден.")
                    return

                conn.execute(
                    """
                    INSERT INTO expenses (object_id, amount, category, note, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (object_id, amount, category, note, datetime.now().isoformat())
                )

            await message.answer(
                f"✅ Расход {amount:,.0f} ₽ добавлен в объект #{object_id}.\n"
                f"Категория: {category}",
                reply_markup=main_keyboard()
            )
            return

        await message.answer(
            "Не понял формат.\n\n"
            "Объект: <code>Название | Сумма договора</code>\n"
            "Расход: <code>ID | Сумма | Категория | Комментарий</code>",
            parse_mode="HTML"
        )

    except ValueError:
        await message.answer("Проверь сумму и ID объекта: они должны быть числами.")


async def main():
    if not TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN")

    init_db()
    bot = Bot(token=TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
