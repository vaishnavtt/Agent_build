from contextlib import asynccontextmanager
from typing import Any, Callable, Optional
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from app.core.config import settings
from app.core.logging import configure_logging
from app.database.session import engine, init_db
from app.api.v1.router import api_v1_router, create_api_router
from app.services.baseline_payload import AuthorizedPlanSource, Member1AuthorizedPlanAdapter


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifecycle events: configure redacted logging and run fail-closed database migrations."""
    configure_logging(settings.LOG_LEVEL)
    init_db(engine)
    yield


def resolve_authoritative_baseline_lookup() -> Optional[Callable[[Request, str, str], Optional[Any]]]:
    """
    Resolve Alan's authoritative baseline lookup callable if published in Member 1's services
    as a module-level function. Returns None cleanly when unpublished so startup never
    substitutes an in-memory or fake store.
    """
    for module_path in ("app.services.baseline_service", "app.services.workflow_service"):
        try:
            module = __import__(module_path, fromlist=["authoritative_baseline_lookup"])
        except ImportError:
            continue
        lookup = getattr(module, "authoritative_baseline_lookup", None)
        if callable(lookup):
            return lookup
    return None


def _resolve_m1_authorized_plan_reader() -> Optional[AuthorizedPlanSource]:
    """
    Instantiate Alan's DB-backed M1AuthorizedPlanReader when it is published in
    app.services.authorized_plan_reader. Returns None cleanly when unpublished so
    startup never substitutes a fake or in-memory reader.
    Does not duplicate Alan's implementation; only imports and instantiates it.
    """
    try:
        m1_module = __import__(
            "app.services.authorized_plan_reader", fromlist=["M1AuthorizedPlanReader"]
        )
    except ImportError:
        return None
    reader_cls = getattr(m1_module, "M1AuthorizedPlanReader", None)
    if reader_cls is None or not callable(reader_cls):
        return None
    try:
        return reader_cls()
    except Exception:
        return None


def _resolve_m1_authoritative_baseline_registrar() -> Optional[Any]:
    """
    Instantiate the M2-owned adapter that binds Alan's authoritative DB-backed
    RequirementBaselineService to the Member 2 AuthoritativeBaselineRegistrar protocol.
    Returns None cleanly when the required provider implementation is unavailable.
    """
    try:
        from app.services.authorized_plan_registrar import M1AuthoritativeBaselineRegistrar
    except Exception:
        return None
    try:
        # Verify Alan's provider is actually published; fail closed when missing.
        __import__(
            "app.services.requirement_baseline_service",
            fromlist=["RequirementBaselineService"],
        )
    except ImportError:
        return None
    try:
        return M1AuthoritativeBaselineRegistrar()
    except Exception:
        return None


def configure_authorized_plan_reader(
    app: FastAPI,
    *,
    authorized_plan_reader: Optional[AuthorizedPlanSource] = None,
    authoritative_baseline_lookup: Optional[Callable[[Request, str, str], Optional[Any]]] = None,
) -> Optional[AuthorizedPlanSource]:
    """
    Mount `app.state.authorized_plan_reader` using the first available real provider:
    1. An explicit authorized_plan_reader passed by the caller (test injection or future override).
    2. A legacy module-level authoritative_baseline_lookup callable wrapped in Member1AuthorizedPlanAdapter.
    3. Alan's DB-backed M1AuthorizedPlanReader from app.services.authorized_plan_reader.
    Falls back to None so generation fails closed with HTTP 503 when no real provider is available.
    Never substitutes an in-memory or fake production store.
    """
    if authorized_plan_reader is not None:
        reader: Optional[AuthorizedPlanSource] = authorized_plan_reader
    else:
        lookup = (
            authoritative_baseline_lookup
            if authoritative_baseline_lookup is not None
            else resolve_authoritative_baseline_lookup()
        )
        if lookup is not None:
            reader = Member1AuthorizedPlanAdapter(lookup_fn=lookup)
        else:
            # Try Alan's DB-backed reader directly (app.services.authorized_plan_reader.M1AuthorizedPlanReader).
            reader = _resolve_m1_authorized_plan_reader()
    app.state.authorized_plan_reader = reader
    return reader


def configure_authoritative_baseline_registrar(
    app: FastAPI,
    *,
    authorized_baseline_registrar: Optional[Any] = None,
) -> Optional[Any]:
    """
    Mount `app.state.authorized_baseline_registrar` using the first available real provider:
    1. An explicit registrar passed by the caller (isolated test injection).
    2. The M2 adapter backed by Alan's authoritative RequirementBaselineService.
    Falls back to None so registration/generation fails closed when no real provider is available.
    Never substitutes an in-memory or fake production store.
    """
    registrar = (
        authorized_baseline_registrar
        if authorized_baseline_registrar is not None
        else _resolve_m1_authoritative_baseline_registrar()
    )
    app.state.authorized_baseline_registrar = registrar
    return registrar


def create_app(
    *,
    assembly_routes: bool = True,
    authorized_plan_reader: Optional[AuthorizedPlanSource] = None,
    authoritative_baseline_lookup: Optional[Callable[[Request, str, str], Optional[Any]]] = None,
    authorized_baseline_registrar: Optional[Any] = None,
) -> FastAPI:
    app = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        description="AgentForge AI - Autonomous visual workflow builder & execution engine backend.",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.BACKEND_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    router = api_v1_router if assembly_routes else create_api_router(assembly_routes=False)
    app.include_router(router, prefix=settings.API_V1_PREFIX)
    configure_authorized_plan_reader(
        app,
        authorized_plan_reader=authorized_plan_reader,
        authoritative_baseline_lookup=authoritative_baseline_lookup,
    )
    configure_authoritative_baseline_registrar(
        app,
        authorized_baseline_registrar=authorized_baseline_registrar,
    )

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse(url="/docs")

    return app


app = create_app()
