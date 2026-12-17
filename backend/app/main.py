from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from app.core.config import settings
from app.core.observability import get_correlation_id, set_correlation_id
from app.core.redis_client import close_redis_client, ping_redis
from app.api.v1.api import api_router

from contextlib import asynccontextmanager
from pathlib import Path
import logging

logger = logging.getLogger(__name__)

FRONTEND_DIST_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
FRONTEND_INDEX_FILE = FRONTEND_DIST_DIR / "index.html"

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Auto-initialize database schema, apply column migrations, and seed initial demo data
    try:
        from app.db.init_db import init_db
        init_db()
        logger.info("Database schema initialized and verified successfully.")
        from app.services.land_plan_service import recover_interrupted_land_plan_jobs
        recover_interrupted_land_plan_jobs()
    except Exception as e:
        logger.error(f"Error auto-initializing database: {e}")
    try:
        yield
    finally:
        try:
            close_redis_client()
        except Exception as e:
            logger.warning(f"Error closing Redis client during shutdown: {e}")

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    description="Kshetra Real Estate Operating System API Backend",
    lifespan=lifespan
)

# Set up CORS middleware to support both local development and hosted frontend origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_origin_regex=r"^https?://.*$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API v1 router
app.include_router(api_router, prefix=settings.API_V1_STR)


@app.middleware("http")
async def correlation_id_middleware(request: Request, call_next):
    cid = set_correlation_id(request.headers.get("X-Request-ID") or request.headers.get("X-Correlation-ID"))
    response = await call_next(request)
    response.headers["X-Correlation-ID"] = cid
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    cid = get_correlation_id()
    logger.exception(f"Unhandled error [{cid}] on {request.method} {request.url.path}: {type(exc).__name__}")
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An unexpected internal server error occurred.",
            "errorCode": "INTERNAL_SERVER_ERROR",
            "correlationId": cid,
        },
    )

@app.get("/health", tags=["Health Check"])
def health():
    db_status = "ok"
    try:
        from sqlalchemy import text
        from app.db.session import SessionLocal
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
    except Exception as e:
        db_status = f"error: {type(e).__name__}: {str(e)}"
    redis_status = ping_redis()
    return {
        "status": "online",
        "database": db_status,
        "redis": redis_status,
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs_url": "/docs"
    }

@app.get("/", tags=["Health Check"])
def root(request: Request):
    accept = request.headers.get("accept", "")
    if "text/html" in accept and FRONTEND_INDEX_FILE.exists():
        return FileResponse(str(FRONTEND_INDEX_FILE))
    return {
        "status": "online",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs_url": "/docs"
    }

# Serve built React SPA assets & client-side routes when frontend/dist exists (single-host deployment)
if FRONTEND_DIST_DIR.exists():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path.startswith("api/") or full_path in {"docs", "redoc", "openapi.json"}:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Not found")
        dist_root = FRONTEND_DIST_DIR.resolve()
        candidate = (FRONTEND_DIST_DIR / full_path).resolve()
        if full_path and candidate.is_relative_to(dist_root) and candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))
        if FRONTEND_INDEX_FILE.exists():
            return FileResponse(str(FRONTEND_INDEX_FILE))
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Frontend bundle not built")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
