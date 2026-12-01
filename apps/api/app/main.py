import asyncio
import logging

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.utc import install_utc_json_encoder
from app.middleware import (
    create_legal_disclosure_gate,
    create_rate_limit_middleware,
    create_security_headers_middleware,
)
from app.api.deps import SessionLocal
from app.services.account_cleanup import deactivate_stale_unverified_accounts
from app.services.operational_health import BACKEND_VERSION, install_error_capture, mark_background_job

logger = logging.getLogger(__name__)
install_error_capture()


async def _account_cleanup_loop() -> None:
    while True:
        try:
            db = SessionLocal()
            try:
                deactivate_stale_unverified_accounts(db)
                mark_background_job("account_cleanup", status="healthy")
            finally:
                db.close()
        except Exception as exc:
            mark_background_job("account_cleanup", status="failed", error=str(exc))
            logger.exception("Scheduled stale account cleanup failed")
        await asyncio.sleep(settings.ACCOUNT_CLEANUP_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cleanup_task = asyncio.create_task(_account_cleanup_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()
        await asyncio.gather(cleanup_task, return_exceptions=True)

install_utc_json_encoder()

app = FastAPI(title="BracketWorks API", version=BACKEND_VERSION, redirect_slashes=False, lifespan=lifespan)


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


origins = _split_csv(settings.CORS_ORIGINS)
allow_origin_regex = None
if settings.is_development:
    origins = list(dict.fromkeys(origins + _split_csv(settings.DEV_CORS_ORIGINS)))
    allow_origin_regex = r"https?://(localhost|127\.0\.0\.1|\d{1,3}(?:\.\d{1,3}){3})(:\d+)?"

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=allow_origin_regex,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "Idempotency-Key",
        settings.CSRF_HEADER_NAME,
    ],
)

app.middleware("http")(create_legal_disclosure_gate())
app.middleware("http")(create_rate_limit_middleware())
app.middleware("http")(create_security_headers_middleware())


@app.get("/")
async def root():
    return {
        "message": "BracketWorks API is running!",
        "version": BACKEND_VERSION,
        "status": "healthy",
    }


@app.get("/health")
async def health_check():
    return {"status": "ok", "message": "API is running"}


app.include_router(api_router, prefix="/api/v1")
