from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from app.core.config import settings
from app.core.logging import configure_logging
from app.database.session import engine, init_db
from app.api.v1.router import api_v1_router, create_api_router
from app.services.authorized_plan_reader import M1AuthorizedPlanReader
from app.services.assertion_result_store import M1AssertionResultStore


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifecycle events: configure redacted logging and run fail-closed database migrations."""
    configure_logging(settings.LOG_LEVEL)
    init_db(engine)
    import app.database.session as _session_module
    app.state.authorized_plan_reader = M1AuthorizedPlanReader(session_factory=_session_module.SessionLocal)
    app.state.assertion_result_store = M1AssertionResultStore(session_factory=_session_module.SessionLocal)
    yield


def create_app(*, assembly_routes: bool = True) -> FastAPI:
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

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse(url="/docs")

    return app


app = create_app()
