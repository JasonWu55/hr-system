"""HR Dashboard — a lightweight FastAPI admin console that proxies to hr-api.

Auth model:
- The admin logs in with ADMIN_PASSWORD; this becomes a signed-cookie session
  (Starlette SessionMiddleware, secret = DASHBOARD_SECRET).
- Every page route and every /api/* proxy route is gated by `require_admin`.
- Proxy routes forward to hr-api with HR_ADMIN_TOKEN (see app/proxy.py); the
  browser never holds an hr-api credential.
"""
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .proxy import call_hr_api, close_client

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
DASHBOARD_SECRET = os.environ.get("DASHBOARD_SECRET", "")
DOCS_PATH = os.environ.get("DOCS_PATH", "/app/docs")  # policy docs = the agent's KB

# Fail fast: a missing secret would let anyone forge a signed admin-session cookie.
# No hardcoded fallback — the session secret must be set.
if not DASHBOARD_SECRET:
    raise RuntimeError("DASHBOARD_SECRET must be set (used to sign admin session cookies)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await close_client()


app = FastAPI(title="HR Dashboard", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=DASHBOARD_SECRET)

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")


# ---- auth ----
def require_admin(request: Request) -> None:
    """Gate page routes: redirect unauthenticated browsers to /login.

    Raises an HTTPException carrying a 303 redirect so FastAPI short-circuits the
    route. For /api/* the front-end gets a 401 instead (see require_admin_api).
    """
    if not request.session.get("admin"):
        raise HTTPException(status_code=303, headers={"Location": "/login"})


def require_admin_api(request: Request) -> None:
    """Gate proxy routes: a logged-out fetch() should see a clean 401, not a redirect."""
    if not request.session.get("admin"):
        raise HTTPException(status_code=401, detail="not authenticated")


# Redirect HTTPExceptions raised by require_admin become real 303 responses.
@app.exception_handler(HTTPException)
async def _redirecting_http_exc(request: Request, exc: HTTPException):
    if exc.status_code == 303 and exc.headers and "Location" in exc.headers:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


# ---- health (open) ----
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


# ---- login / logout ----
@app.get("/login")
def login_page(request: Request):
    if request.session.get("admin"):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request=request, name="login.html", context={})


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    if ADMIN_PASSWORD and secrets.compare_digest(password, ADMIN_PASSWORD):
        request.session["admin"] = True
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": "Incorrect password."},
        status_code=401,
    )


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---- page routes (admin-gated) ----
_PAGES = {
    "/": ("index.html", "overview"),
    "/api-keys": ("api-keys.html", "api-keys"),
    "/employees": ("employees.html", "employees"),
    "/leave": ("leave.html", "leave"),
    "/attendance": ("attendance.html", "attendance"),
    "/balances": ("balances.html", "balances"),
    "/knowledge": ("knowledge.html", "knowledge"),
}


def _page(request: Request, template: str, active: str):
    return templates.TemplateResponse(
        request=request, name=template, context={"active": active}
    )


@app.get("/", dependencies=[Depends(require_admin)])
def page_overview(request: Request):
    return _page(request, *_PAGES["/"])


@app.get("/api-keys", dependencies=[Depends(require_admin)])
def page_api_keys(request: Request):
    return _page(request, *_PAGES["/api-keys"])


@app.get("/employees", dependencies=[Depends(require_admin)])
def page_employees(request: Request):
    return _page(request, *_PAGES["/employees"])


@app.get("/leave", dependencies=[Depends(require_admin)])
def page_leave(request: Request):
    return _page(request, *_PAGES["/leave"])


@app.get("/attendance", dependencies=[Depends(require_admin)])
def page_attendance(request: Request):
    return _page(request, *_PAGES["/attendance"])


@app.get("/balances", dependencies=[Depends(require_admin)])
def page_balances(request: Request):
    return _page(request, *_PAGES["/balances"])


@app.get("/knowledge", dependencies=[Depends(require_admin)])
def page_knowledge(request: Request):
    return _page(request, *_PAGES["/knowledge"])


# ---- proxy routes (admin-gated) → hr-api with HR_ADMIN_TOKEN ----
def _relay(resp) -> Response:
    """Faithfully relay an hr-api response: same status code, JSON body when present."""
    ctype = resp.headers.get("content-type", "")
    if "application/json" in ctype:
        return JSONResponse(content=resp.json(), status_code=resp.status_code)
    return Response(content=resp.content, status_code=resp.status_code, media_type=ctype or None)


# Knowledge base (read-only view of the policy docs the agent ingests).
# Local file reads — no hr-api involved; the docs dir is mounted into this container.
@app.get("/api/knowledge", dependencies=[Depends(require_admin_api)])
def list_knowledge():
    docs = Path(DOCS_PATH)
    if not docs.is_dir():
        return JSONResponse([])
    items = []
    for p in sorted(docs.glob("*.md")):
        title = p.stem
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("#"):
                    title = line.lstrip("#").strip()
                    break
        except OSError:
            pass
        items.append({"name": p.name, "title": title})
    return JSONResponse(items)


@app.get("/api/knowledge/{name}", dependencies=[Depends(require_admin_api)])
def get_knowledge(name: str):
    # ponytail: parent-dir + .md guard blocks path traversal; docs dir is flat.
    docs = Path(DOCS_PATH).resolve()
    target = (docs / name).resolve()
    if target.parent != docs or target.suffix != ".md" or not target.is_file():
        raise HTTPException(404, "document not found")
    return JSONResponse({"name": name, "content": target.read_text(encoding="utf-8")})


# API keys
@app.get("/api/api-keys", dependencies=[Depends(require_admin_api)])
async def proxy_list_api_keys():
    return _relay(await call_hr_api("GET", "/api-keys"))


@app.post("/api/api-keys", dependencies=[Depends(require_admin_api)])
async def proxy_create_api_key(request: Request):
    body = await request.json()
    return _relay(await call_hr_api("POST", "/api-keys", json=body))


@app.post("/api/api-keys/{key_id}/revoke", dependencies=[Depends(require_admin_api)])
async def proxy_revoke_api_key(key_id: int):
    return _relay(await call_hr_api("POST", f"/api-keys/{key_id}/revoke"))


# Employees
@app.get("/api/employees", dependencies=[Depends(require_admin_api)])
async def proxy_list_employees():
    return _relay(await call_hr_api("GET", "/employees"))


@app.post("/api/employees", dependencies=[Depends(require_admin_api)])
async def proxy_create_employee(request: Request):
    body = await request.json()
    return _relay(await call_hr_api("POST", "/employees", json=body))


@app.get("/api/employees/{employee_id}/leave-balance", dependencies=[Depends(require_admin_api)])
async def proxy_employee_leave_balance(employee_id: int):
    return _relay(await call_hr_api("GET", f"/employees/{employee_id}/leave-balance"))


# Leave
@app.get("/api/leave", dependencies=[Depends(require_admin_api)])
async def proxy_list_leave(request: Request):
    return _relay(await call_hr_api("GET", "/leave", params=dict(request.query_params)))


@app.post("/api/leave/{request_id}/approve", dependencies=[Depends(require_admin_api)])
async def proxy_approve_leave(request_id: int, request: Request):
    body = await request.json()
    return _relay(await call_hr_api("POST", f"/leave/{request_id}/approve", json=body))


@app.post("/api/leave/{request_id}/reject", dependencies=[Depends(require_admin_api)])
async def proxy_reject_leave(request_id: int, request: Request):
    body = await request.json()
    return _relay(await call_hr_api("POST", f"/leave/{request_id}/reject", json=body))


# Attendance
@app.get("/api/attendance", dependencies=[Depends(require_admin_api)])
async def proxy_list_attendance(request: Request):
    return _relay(await call_hr_api("GET", "/attendance", params=dict(request.query_params)))
