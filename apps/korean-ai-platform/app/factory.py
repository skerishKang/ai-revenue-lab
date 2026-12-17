"""Application factory for the Korean AI API Provider Phase 0 Demo (Starlette)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from app.config import settings

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _build_root_static_routes() -> list[Route]:
    """Build root-level routes for static files (Worker [assets] compat)."""
    _ROOT_STATIC = {
        "app.css": "text/css",
        "workspace-console.css": "text/css",
        "workspace-console-responsive.css": "text/css",
        "app.js": "application/javascript",
        "workspace.js": "application/javascript",
        "start.js": "application/javascript",
        "start.css": "text/css",
    }

    def _make_handler(filename: str, media_type: str):
        async def _handler(request: Request):
            file_path = _STATIC_DIR / filename
            if file_path.is_file():
                return HTMLResponse(
                    content=file_path.read_bytes(), media_type=media_type
                )
            return HTMLResponse("Not Found", status_code=404)

        return _handler

    routes: list[Route] = []
    for name, mime in _ROOT_STATIC.items():
        routes.append(Route(f"/{name}", endpoint=_make_handler(name, mime), methods=["GET"]))
    return routes


def _build_jinja_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )

    json_kwargs = dict(env.policies.get("json.dumps_kwargs", {}))
    json_kwargs["ensure_ascii"] = False
    env.policies["json.dumps_kwargs"] = json_kwargs

    def _krw(value: float | int) -> str:
        return f"{value:,.1f}원" if value < 100 else f"{value:,.0f}원"

    env.filters["krw"] = _krw
    env.globals["demo_mode"] = settings.demo_mode

    from app.pilot.config import pilot_settings
    env.globals["pilot_configured"] = pilot_settings.configured

    from app.pilot.locale import PLATFORM_SITE_NAME
    from app.pilot.b14_runtime_config import runtime_config
    from app.pilot.platform_secrets import any_platform_secret_present
    env.globals["b14_provider_mode"] = runtime_config.provider_mode
    env.globals["b14_has_key"] = any_platform_secret_present()
    env.globals["b14_site_name"] = PLATFORM_SITE_NAME

    return env


#: A deployed commit, as the host deploy names a release directory.
_RELEASE_SHA = re.compile(r"[0-9a-f]{40}")


def release_sha_of(module_file) -> str:
    """The commit whose release tree holds ``module_file``, or ``"unknown"``.

    The host deploy runs B14 from a link it points at
    ``<release root>/<sha>/apps/korean-ai-platform`` and proves what runs by
    that link's real path (deploy/host-com2/deploy_from_main.sh,
    ``b14_matches_previous_release``). So the real path of this module names
    the commit the process loaded. Only a 40-hex directory name in exactly that
    position counts; a plain checkout, a Worker bundle or an unreadable path is
    "unknown", and no other part of the path leaves this function.
    """
    try:
        package = Path(module_file).resolve().parent
        project = package.parent
        apps = project.parent
        candidate = apps.parent.name
    except Exception:
        return "unknown"
    if (package.name, project.name, apps.name) != ("app", "korean-ai-platform", "apps"):
        return "unknown"
    return candidate if _RELEASE_SHA.fullmatch(candidate) else "unknown"


#: Read once at import: the tree this process loaded.
RUNNING_RELEASE_SHA = release_sha_of(__file__)


async def _health(request: Request) -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "app": "korean-ai-platform",
        "phase": "api-provider-phase0",
        "demo_mode": settings.demo_mode,
        # #10039 follow-up: the running release, so a mixed deploy is visible.
        "sha": RUNNING_RELEASE_SHA,
    })


def create_app() -> Starlette:
    jinja_env = _build_jinja_env()

    routes: list[Any] = [
        Route("/health", endpoint=_health, methods=["GET"]),
    ]

    app = Starlette(routes=routes)
    app.state.jinja_env = jinja_env
    from app.pilot.deferred_writes import DeferredWritesMiddleware
    app.add_middleware(DeferredWritesMiddleware)

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
        # Also serve static files at root for Worker [assets] compatibility
        _static_routes = _build_root_static_routes()
        for sr in _static_routes:
            app.router.routes.append(sr)

    from app import routes as phase0_routes
    app.router.routes.extend(phase0_routes.router.routes)

    # Phase 1: BYOK Gateway Pilot. The multimodal contract is installed as a
    # narrow wrapper around the existing deep validator so all text-only
    # requests continue to use the original validation path unchanged.
    from app.pilot import gateway as pilot_gateway
    from app.pilot.multimodal_contract import install_gateway_multimodal_contract

    install_gateway_multimodal_contract(pilot_gateway)
    pilot_api_router = pilot_gateway.router

    # B66 live image registration bridge (#3249).  Import after installing the
    # canonical multimodal wrapper because this endpoint deliberately reuses
    # pilot_gateway._validate_body / _handle_alpha_chat rather than defining a
    # second image execution authority.
    from app.b66_quote_endpoint import router as b66_quote_router

    # Slice 12: preview-only manual-route streaming surface. Import after the
    # multimodal contract installation so its reuse of the canonical validator
    # observes the same installed validation authority as the main gateway.
    from app.pilot.stream_gateway import router as pilot_stream_router

    # Provider-neutral readiness truth for deployment gates. This endpoint is
    # read-only and never performs an upstream Provider call.
    from app.pilot.provider_readiness import router as provider_readiness_router

    # #5318: owner read access to the durable call ledger. Reachable only by a
    # proven server-to-server caller, so it mounts with the other JSON lanes.
    from app.pilot.call_ledger_admin import router as call_ledger_admin_router
    # Credential-slot status is a metadata read over the same slot names and the
    # same call ledger. It uses the same caller proof and never returns a value.
    from app.pilot.credential_slots_admin import router as credential_slots_router
    # Owner write surface for the model catalog and credential slots. Same
    # caller proof; the write itself happens where the env file lives.
    from app.pilot.model_admin_ops import router as model_admin_ops_router
    # One-step Provider registration on the same proof (#9346).
    from app.pilot.provider_register import router as provider_register_router
    from app.pilot.pc_work_metrics_routes import router as pc_work_metrics_router
    # One image page per request under its own bounded policy (#5568). The
    # route itself is off unless the deployment opens B14_SCAN_READ_ENABLED.
    from app.pilot.scan_read_routes import router as scan_read_router

    # #9586: lovetree 전용 초안 창구. 저장·수정 API는 추가하지 않는다.
    from app.pilot.scout_draft_routes import router as scout_draft_router
    # #9622: capture 대화만 제공하고 칸 제안은 사용자 검토 뒤 호출자가 적용한다.
    from app.pilot.lovetree_assistant_routes import router as lovetree_assistant_router
    # #2351 4단계: 공개 글 위반 판정만 반환하고 숨김 적용은 호출자가 한다.
    from app.pilot.community_moderation_routes import router as community_moderation_router
    # #9698: 러브트리 사용자 글 번역 창구. 등급 한도는 호출자가 지키고
    # B14는 전체 물리 보호 상한만 지킨다.
    from app.pilot.translate_routes import router as translate_router
    # #9938 stage 1: generic one-shot task window (app-key only, no streaming).
    from app.pilot.generic_task_routes import router as generic_task_router
    from app.pilot.ui import router as pilot_ui_router
    from starlette.routing import Route as StarletteRoute

    for route in [
        *pilot_api_router.routes,
        *pilot_stream_router.routes,
        *provider_readiness_router.routes,
        *pc_work_metrics_router.routes,
        *call_ledger_admin_router.routes,
        *credential_slots_router.routes,
        *model_admin_ops_router.routes,
        *provider_register_router.routes,
        *scan_read_router.routes,
        *scout_draft_router.routes,
        *lovetree_assistant_router.routes,
        *community_moderation_router.routes,
        *translate_router.routes,
        *generic_task_router.routes,
    ]:
        new_route = StarletteRoute(
            path="/api/pilot" + route.path,
            endpoint=route.endpoint,
            methods=list(route.methods) if route.methods else ["GET"],
        )
        app.router.routes.append(new_route)
    for route in pilot_ui_router.routes:
        app.router.routes.append(route)

    for route in b66_quote_router.routes:
        new_route = StarletteRoute(
            path="/api/b66" + route.path,
            endpoint=route.endpoint,
            methods=list(route.methods) if route.methods else ["POST"],
        )
        app.router.routes.append(new_route)

    # Phase 3: Korean session workspace
    from app.pilot.workspace import router as workspace_router
    app.router.routes.extend(workspace_router.routes)

    return app


def render_template(
    request: Request,
    template_name: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    jinja_env = request.app.state.jinja_env
    template = jinja_env.get_template(template_name)
    ctx = dict(context or {})
    ctx["request"] = request
    return HTMLResponse(template.render(ctx), status_code=status_code)
