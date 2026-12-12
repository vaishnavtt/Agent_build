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
    Resolve Alan's authoritative baseline lookup callable if published in Member 1's services.
    Returns None cleanly when unpublished so startup never substitutes an in-memory or fake store.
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


def configure_authorized_plan_reader(
    app: FastAPI,
    *,
    authorized_plan_reader: Optional[AuthorizedPlanSource] = None,
    authoritative_baseline_lookup: Optional[Callable[[Request, str, str], Optional[Any]]] = None,
) -> Optional[AuthorizedPlanSource]:
    """
    Mount `app.state.authorized_plan_reader` through `Member1AuthorizedPlanAdapter` when an
    authoritative lookup provider is available, or keep it None so generation fails closed (HTTP 503).
    """
    if authorized_plan_reader is not None:
        reader: Optional[AuthorizedPlanSource] = authorized_plan_reader
    else:
        lookup = (
            authoritative_baseline_lookup
            if authoritative_baseline_lookup is not None
            else resolve_authoritative_baseline_lookup()
        )
        reader = Member1AuthorizedPlanAdapter(lookup_fn=lookup) if lookup is not None else None
    app.state.authorized_plan_reader = reader
    return reader


def create_app(
    *,
    assembly_routes: bool = True,
    authorized_plan_reader: Optional[AuthorizedPlanSource] = None,
    authoritative_baseline_lookup: Optional[Callable[[Request, str, str], Optional[Any]]] = None,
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

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse(url="/docs")

    return app


app = create_app()
