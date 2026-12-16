from fastapi import APIRouter

from app.api.v1.endpoints import member4_authorized_execution, draft_testing
from app.api.v1.endpoints import executions, health, official_generation, reliability, repair, workflows


def create_api_router(*, assembly_routes: bool) -> APIRouter:
    router = APIRouter()
    router.include_router(health.router, tags=["Health"])
    if assembly_routes:
        router.include_router(official_generation.router, prefix="/workflows", tags=["Workflows"])
        router.include_router(repair.router, prefix="/repair", tags=["Repair"])
    router.include_router(workflows.router, prefix="/workflows", tags=["Workflows"])
    router.include_router(draft_testing.router, prefix="/workflows", tags=["Draft testing"])
    router.include_router(reliability.router, prefix="/workflows", tags=["Reliability"])
    router.include_router(executions.router, prefix="/executions", tags=["Executions"])
    router.include_router(member4_authorized_execution.router)
    return router


api_v1_router = create_api_router(assembly_routes=True)
