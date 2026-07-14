import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from strawberry.fastapi import GraphQLRouter

from app.config import settings
from app.database import close_db, init_db
from app.schema import schema
from app.task_utils import cancel_all_tasks

# ログ設定
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """アプリケーションライフサイクル管理"""
    # Startup
    await init_db()
    logger.info("Database initialized")

    # セキュリティ警告
    if not settings.ANTHROPIC_API_KEY:
        logger.warning("ANTHROPIC_API_KEY is not set. Image generation with Claude will not work.")

    yield
    # Shutdown
    await cancel_all_tasks()
    await close_db()
    logger.info("Database connection closed")


app = FastAPI(
    title="Food Connection Recorder API",
    version="1.0.0",
    lifespan=lifespan
)

# CORS設定
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_URL],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

# GraphQLエンドポイント
graphql_app = GraphQLRouter(
    schema,
    graphiql=settings.GRAPHQL_PLAYGROUND,
    subscription_protocols=["graphql-transport-ws", "graphql-ws"]
)

app.include_router(graphql_app, prefix="/graphql")


@app.get("/health")
async def health_check():
    """ヘルスチェックエンドポイント"""
    return {"status": "ok"}


@app.get("/")
async def root():
    """ルートエンドポイント"""
    return {
        "message": "Food Connection Recorder API",
        "graphql": "/graphql",
        "health": "/health"
    }
