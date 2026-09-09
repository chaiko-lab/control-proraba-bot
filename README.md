# control-proraba-bot
Telegram-бот для учёта объектов, расходов и прибыли

## Веб-панель директора

Панель работает в режиме только чтения и использует существующую PostgreSQL-базу. Она не меняет Telegram-логику и не выполняет операции записи в базу.

### Локальный запуск

Задайте переменные окружения `DATABASE_URL`, `DASHBOARD_LOGIN`, `DASHBOARD_PASSWORD`, `SESSION_SECRET` и `OWNER_TELEGRAM_ID`, затем запустите:

```bash
uvicorn web.app:app --host 0.0.0.0 --port ${PORT:-8000}
```

Порт берётся из `PORT`, по умолчанию используется `8000`.

### Railway

Start Command:

```bash
uvicorn web.app:app --host 0.0.0.0 --port $PORT
```

Переменные Railway:

```text
DATABASE_URL=${{Postgres.DATABASE_URL}}
DASHBOARD_LOGIN
DASHBOARD_PASSWORD
SESSION_SECRET
OWNER_TELEGRAM_ID
```
