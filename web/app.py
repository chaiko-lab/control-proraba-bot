import os
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

BASE_DIR = Path(__file__).resolve().parent
CONFIG_NAMES = (
    "DATABASE_URL",
    "DASHBOARD_LOGIN",
    "DASHBOARD_PASSWORD",
    "SESSION_SECRET",
    "OWNER_TELEGRAM_ID",
)


def get_config() -> dict[str, str]:
    missing = [name for name in CONFIG_NAMES if not os.getenv(name)]
    if missing:
        raise RuntimeError(
            "Не заданы обязательные переменные окружения: " + ", ".join(missing)
        )
    return {name: os.environ[name] for name in CONFIG_NAMES}


def format_money(value: Any) -> str:
    amount = Decimal(str(value or 0)).quantize(Decimal("0.01"))
    formatted = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    if formatted.endswith(",00"):
        formatted = formatted[:-3]
    return f"{formatted} ₽"


def format_date(value: Any) -> str:
    return value.strftime("%d.%m.%Y %H:%M") if value else "Не указано"


@asynccontextmanager
async def lifespan(application: FastAPI):
    config = get_config()
    try:
        owner_id = int(config["OWNER_TELEGRAM_ID"])
    except ValueError as exc:
        raise RuntimeError("OWNER_TELEGRAM_ID должен быть числом") from exc
    application.state.config = config
    application.state.owner_id = owner_id
    application.state.pool = await asyncpg.create_pool(config["DATABASE_URL"], min_size=1, max_size=5)
    try:
        yield
    finally:
        await application.state.pool.close()


app = FastAPI(title="Контроль прораба", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def serializer(request: Request) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(request.app.state.config["SESSION_SECRET"])


def is_authenticated(request: Request) -> bool:
    token = request.cookies.get("dashboard_session")
    if not token:
        return False
    try:
        data = serializer(request).loads(token, max_age=60 * 60 * 12)
        return data.get("login") == request.app.state.config["DASHBOARD_LOGIN"]
    except (BadSignature, SignatureExpired):
        return False


def render(request: Request, template: str, **context: Any) -> HTMLResponse:
    status_code = context.pop("status_code", 200)
    context["request"] = request
    context["authenticated"] = is_authenticated(request)
    context["format_money"] = format_money
    return templates.TemplateResponse(
        request=request, name=template, context=context, status_code=status_code
    )


@app.middleware("http")
async def require_authentication(request: Request, call_next):
    public = request.url.path == "/login" or request.url.path == "/health" or request.url.path.startswith("/static/")
    if not public and not is_authenticated(request):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request, login: str = Form(""), password: str = Form("")):
    config = request.app.state.config
    if login != config["DASHBOARD_LOGIN"] or password != config["DASHBOARD_PASSWORD"]:
        return render(request, "login.html", error="Неверный логин или пароль")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "dashboard_session",
        serializer(request).dumps({"login": login}),
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        max_age=60 * 60 * 12,
    )
    return response


@app.post("/logout")
async def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("dashboard_session")
    return response


async def director_company(request: Request) -> asyncpg.Record | None:
    async with request.app.state.pool.acquire() as connection:
        return await connection.fetchrow(
            "SELECT id, name FROM companies WHERE owner_telegram_id = $1 LIMIT 1",
            request.app.state.owner_id,
        )


async def dashboard_data(request: Request, company_id: int) -> dict[str, Any]:
    async with request.app.state.pool.acquire() as connection:
        summary = await connection.fetchrow(
            """
            SELECT COUNT(o.id)::int AS objects_count,
                   COUNT(o.id) FILTER (WHERE o.status NOT IN ('✅ Завершён', '❌ Отменён'))::int AS active_count,
                   COALESCE(SUM(o.contract_amount), 0) AS contracts,
                   COALESCE(SUM(o.advance_amount), 0) AS advances,
                   COALESCE((SELECT SUM(e.amount) FROM expenses e JOIN objects eo ON eo.id = e.object_id
                             WHERE eo.company_id = $1), 0) AS expenses
            FROM objects o WHERE o.company_id = $1
            """,
            company_id,
        )
        objects = await connection.fetch(
            """
            SELECT o.id, o.name, o.status, o.contract_amount, o.advance_amount,
                   COALESCE(SUM(e.amount), 0) AS expenses
            FROM objects o LEFT JOIN expenses e ON e.object_id = o.id
            WHERE o.company_id = $1
            GROUP BY o.id ORDER BY o.created_at DESC
            """,
            company_id,
        )
        expenses = await connection.fetch(
            """
            SELECT o.name AS object_name, e.category, e.amount, e.note, e.created_at, e.created_by
            FROM expenses e JOIN objects o ON o.id = e.object_id
            WHERE o.company_id = $1 ORDER BY e.created_at DESC LIMIT 10
            """,
            company_id,
        )
    return {"summary": summary, "objects": objects, "expenses": expenses}


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    try:
        company = await director_company(request)
        if not company:
            return render(request, "error.html", error="Компания директора не найдена")
        data = await dashboard_data(request, company["id"])
        return render(request, "dashboard.html", company=company, **data)
    except Exception:
        return render(request, "error.html", error="Не удалось загрузить данные")


async def object_data(request: Request, company_id: int, object_id: int) -> dict[str, Any] | None:
    async with request.app.state.pool.acquire() as connection:
        item = await connection.fetchrow(
            """
            SELECT o.* FROM objects o WHERE o.id = $1 AND o.company_id = $2
            """,
            object_id,
            company_id,
        )
        if not item:
            return None
        expenses = await connection.fetch(
            """
            SELECT id, created_at, amount, category, note, created_by
            FROM expenses WHERE object_id = $1
              AND EXISTS (SELECT 1 FROM objects WHERE id = $1 AND company_id = $2)
            ORDER BY created_at DESC
            """,
            object_id,
            company_id,
        )
        categories = await connection.fetch(
            """
            SELECT e.category, COALESCE(SUM(e.amount), 0) AS total
            FROM expenses e JOIN objects o ON o.id = e.object_id
            WHERE e.object_id = $1 AND o.company_id = $2
            GROUP BY e.category ORDER BY total DESC
            """,
            object_id,
            company_id,
        )
        foremen = await connection.fetch(
            """
            SELECT cm.name, cm.telegram_id
            FROM object_members om JOIN company_members cm
              ON cm.telegram_id = om.telegram_id AND cm.company_id = $2
            WHERE om.object_id = $1
            ORDER BY cm.name NULLS LAST, cm.telegram_id
            """,
            object_id,
            company_id,
        )
        media_groups = await connection.fetch(
            """
            SELECT mg.caption, mg.created_at, mg.uploaded_by, COUNT(m.id)::int AS files_count
            FROM media_groups mg LEFT JOIN media m ON m.group_id = mg.id
            JOIN objects o ON o.id = mg.object_id
            WHERE mg.object_id = $1 AND o.company_id = $2
            GROUP BY mg.id ORDER BY mg.created_at DESC LIMIT 20
            """,
            object_id,
            company_id,
        )
    total_expenses = sum((Decimal(str(expense["amount"] or 0)) for expense in expenses), Decimal(0))
    return {
        "object": item,
        "expenses": expenses,
        "categories": categories,
        "foremen": foremen,
        "media_groups": media_groups,
        "total_expenses": total_expenses,
        "balance": Decimal(str(item["contract_amount"] or 0)) - total_expenses,
    }


@app.get("/objects/{object_id}", response_class=HTMLResponse)
async def object_detail(request: Request, object_id: int):
    try:
        company = await director_company(request)
        if not company:
            return render(request, "error.html", status_code=404, error="Объект не найден")
        data = await object_data(request, company["id"], object_id)
        if not data:
            return render(request, "error.html", status_code=404, error="Объект не найден")
        return render(request, "object_detail.html", company=company, **data)
    except Exception:
        return render(request, "error.html", error="Не удалось загрузить данные объекта")


@app.exception_handler(404)
async def not_found(request: Request, _exc):
    if request.url.path.startswith("/static/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return render(request, "error.html", error="Страница не найдена")
