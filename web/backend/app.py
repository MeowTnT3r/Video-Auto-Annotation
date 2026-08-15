from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from contextlib import asynccontextmanager
from pathlib import Path
import logging
import os

from src.video_agent.utils.security_utils import install_sensitive_logging_filter

from .database import init_db, engine, Base
from .models import Task, VideoAnnotationRecord, Tag, Setting
from .services.ws_manager import ws_manager
from .services.keyframe_assets import reconcile_staged_deletions
from .request_origin import RequestOriginProtectionMiddleware
from .services.agent import (
    AgentRunRegistry,
    create_agent_checkpointer,
    create_long_term_memory_store,
    get_agent_state_path,
)
from .routes.tags import router as tags_router
from .routes.tasks import router as tasks_router
from .routes.annotations import router as annotations_router
from .routes.settings import router as settings_router
from .routes.knowledge import router as knowledge_router
from .routes.chat import ChatRunReplayStore, router as chat_router

logger = logging.getLogger(__name__)
install_sensitive_logging_filter()

FRONTEND_DIST = Path(__file__).parent.parent / "frontend" / "dist"

_web_port = os.environ.get("VA_PORT", "8000")
#: CORS 白名单（工单 03）：本机后端服务端口 + 前端开发服务器端口
_DEFAULT_CORS_ORIGINS = [
    f"http://localhost:{_web_port}",
    f"http://127.0.0.1:{_web_port}",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
_env_cors_origins = os.environ.get("VA_CORS_ORIGINS", "")
CORS_ALLOWED_ORIGINS = [
    origin.strip() for origin in _env_cors_origins.split(",") if origin.strip()
] or _DEFAULT_CORS_ORIGINS


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_sensitive_logging_filter()
    logger.info("Initializing database...")
    init_db()
    from .database import SessionLocal as current_session_local

    recovery_db = current_session_local()
    try:
        reconcile_staged_deletions(
            {task_id for (task_id,) in recovery_db.query(Task.id).all()},
            {record_id for (record_id,) in recovery_db.query(VideoAnnotationRecord.id).all()},
        )
    finally:
        recovery_db.close()
    _init_default_data()
    agent_checkpointer = create_agent_checkpointer()
    agent_store = create_long_term_memory_store()
    app.state.agent_checkpointer = agent_checkpointer
    app.state.agent_store = agent_store
    app.state.agent_run_registry = AgentRunRegistry()
    chat_run_replay_store = ChatRunReplayStore(get_agent_state_path())
    app.state.chat_run_replay_store = chat_run_replay_store
    logger.info("Database initialized successfully")
    try:
        yield
    finally:
        app.state.agent_run_registry.close()
        agent_checkpointer.close()
        agent_store.close()
        chat_run_replay_store.close()
    logger.info("Shutting down...")


app = FastAPI(
    title="Video Auto Annotation API",
    description="Web API for video annotation with AI analysis",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(
    RequestOriginProtectionMiddleware,
    allowed_origins=CORS_ALLOWED_ORIGINS,
)


class NoCacheIndexMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        path = request.url.path
        if path == "/" or path == "/index.html":
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response


app.add_middleware(NoCacheIndexMiddleware)

app.include_router(tags_router)
app.include_router(tasks_router)
app.include_router(annotations_router)
app.include_router(settings_router)
app.include_router(knowledge_router)
app.include_router(chat_router)


def _init_default_data():
    from sqlalchemy.orm import Session
    from .database import SessionLocal

    db: Session = SessionLocal()
    try:
        existing_tags = db.query(Tag).count()
        if existing_tags == 0:
            default_tags = [
                {
                    "name": "日常活动",
                    "value": "daily_activity",
                    "description": "日常生活中的常规活动",
                    "is_system": True,
                },
                {
                    "name": "非法入侵",
                    "value": "illegal_intrusion",
                    "description": "未经授权进入限制区域",
                    "is_system": True,
                },
                {
                    "name": "财产损坏",
                    "value": "property_damage",
                    "description": "对财产造成损坏的行为",
                    "is_system": True,
                },
                {
                    "name": "社交聚会",
                    "value": "social_gathering",
                    "description": "多人聚集的社交活动",
                    "is_system": True,
                },
                {
                    "name": "车辆移动",
                    "value": "vehicle_movement",
                    "description": "车辆的移动行为",
                    "is_system": True,
                },
                {
                    "name": "动物活动",
                    "value": "animal_activity",
                    "description": "动物的相关活动",
                    "is_system": True,
                },
                {
                    "name": "紧急情况",
                    "value": "emergency_situation",
                    "description": "需要紧急处理的危险情况",
                    "is_system": True,
                },
                {
                    "name": "正常操作",
                    "value": "normal_operation",
                    "description": "正常的操作流程",
                    "is_system": True,
                },
                {
                    "name": "异常视频",
                    "value": "abnormal_video",
                    "description": "视频文件异常（过短、损坏等）",
                    "is_system": True,
                },
            ]
            for tag_data in default_tags:
                tag = Tag(**tag_data)
                db.add(tag)
            db.commit()
            logger.info(f"Initialized {len(default_tags)} default tags")

        existing_settings = db.query(Setting).count()
        if existing_settings == 0:
            default_settings = [
                {"key": "api_key", "value": "", "encrypted": True},
                {"key": "max_workers", "value": "5", "encrypted": False},
                {
                    "key": "ai_base_url",
                    "value": "https://api.xiaomimimo.com/v1",
                    "encrypted": False,
                },
                {"key": "ai_model", "value": "xiaomi/mimo-v2.5", "encrypted": False},
                # P1 知识库：本地嵌入模型完整仓库标识（缺失时嵌入器回退同一默认值）
                {"key": "embedding_model", "value": "BAAI/bge-small-zh-v1.5", "encrypted": False},
            ]
            for setting_data in default_settings:
                setting = Setting(**setting_data)
                db.add(setting)
            db.commit()
            logger.info(f"Initialized {len(default_settings)} default settings")
    except Exception as e:
        logger.error(f"Error initializing default data: {e}")
        db.rollback()
    finally:
        db.close()

    # Provider 配置首启种子：仅首次启动时把 .env/存量旧键写成默认 preset，
    # 此后 Setting 表为配置唯一权威（ADR-0002）；
    # 存量明文密钥在种子/迁移路径上自动加密转换（工单 03）
    from .services.provider_registry import ensure_secrets_encrypted, seed_provider_settings
    from .services.chat_provider_config import ensure_chat_provider_settings

    seed_db: Session = SessionLocal()
    try:
        ensure_chat_provider_settings(seed_db)
        seed_provider_settings(seed_db)
        ensure_secrets_encrypted(seed_db)
    except Exception as e:
        logger.error(f"Error seeding provider settings: {e}")
        seed_db.rollback()
    finally:
        seed_db.close()


@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "message": "Video Annotation API is running"}


@app.get("/api")
async def api_root():
    return {
        "message": "Video Auto Annotation API",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/api/health",
    }


@app.websocket("/api/ws/progress/{task_id}")
async def websocket_progress(websocket: WebSocket, task_id: int):
    await ws_manager.connect(websocket, task_id)
    try:
        while True:
            try:
                data = await websocket.receive_text()
                if data == "ping":
                    await websocket.send_text("pong")
            except WebSocketDisconnect:
                break
    except Exception as e:
        logger.warning(f"WebSocket error for task {task_id}: {e}")
    finally:
        await ws_manager.disconnect(websocket, task_id)


def get_progress_callback(task_id: int):
    """
    Create a progress callback that broadcasts updates via WebSocket.
    This bridges the sync TaskManager thread to the async WebSocket layer.
    """

    def callback(data: dict):
        ws_manager.broadcast_sync(task_id, data)

    return callback


if FRONTEND_DIST.exists() and FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="static")
    logger.info(f"Frontend static files mounted from {FRONTEND_DIST}")
else:
    logger.info(f"Frontend dist not found at {FRONTEND_DIST}, API-only mode")
