from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.routes import router
from app.api.search_console_routes import router as search_console_router
from app.api.source_routes import router as source_router
from app.core.config import settings
from app.core.logging import configure_logging
from app.database.connection import connect_database, close_database
from app.services.ai_runtime import apply_runtime_settings, load_runtime_settings

configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_database()
    apply_runtime_settings(await load_runtime_settings())
    yield
    await close_database()


app = FastAPI(title="Autonomous AI SEO Agent", version="0.1.0",
              description="MongoDB-backed website audits, AEO/GEO and keyword analysis, and reviewed source-code SEO fixes.",
              lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[settings.frontend_origin], allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"], allow_headers=["*"])
app.include_router(router)
app.include_router(search_console_router)
app.include_router(source_router)
