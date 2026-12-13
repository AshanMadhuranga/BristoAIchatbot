from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.development import router as development_router
from app.api.health import router
from app.api.whatsapp import router as whatsapp_router
from app.core.config import get_settings
from app.core.webhook_privacy import WebhookQueryPrivacy

app = FastAPI(title="Bristo AI API", version="0.1.0")
app.add_middleware(WebhookQueryPrivacy)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["GET"],
    allow_headers=["Content-Type"],
)
app.include_router(router, prefix="/api/v1")
app.include_router(whatsapp_router, prefix="/api/v1")


app.include_router(development_router, prefix="/api/v1")



@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    # Do not serialize SQL, bound parameters, connection URLs or customer content.
    return JSONResponse(
        status_code=503, content={"detail": "Database operation unavailable"}
    )


@app.exception_handler(OSError)
async def storage_error(request: Request, exc: OSError) -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"detail": "Storage operation unavailable"}
    )
