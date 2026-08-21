from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from contextlib import asynccontextmanager
from pathlib import Path
import asyncio
import logging
import os

from src.video_agent.utils.security_utils import install_sensitive_logging_filter

from .database import init_db, engine, Base
from .models import Task, VideoAnnotationRecord, Tag, Setting
from .services.ws_manager import ConnectionCapacityError, ws_manager
from .services.task_manager import TaskManager
from .services.keyframe_assets import reconcile_staged_deletions
from .request_origin import (
    RequestOriginProtectionMiddleware,
    is_trusted_request_origin,
    normalize_allowed_origins,
)
from .request_body_limit import SettingsRequestBodyLimitMiddleware
from .component_status import (
    AGENT_DEPENDENCIES_UNAVAILABLE,
    AGENT_RUNTIME_UNAVAILABLE,
    AGENT_STATE_UNAVAILABLE,
    PROVIDER_CONFIGURATION_UNAVAILABLE,
    ComponentStatuses,
    component_state,
    readiness_status,
)
from .services.provider_registry import ProviderConfigError, validate_stored_provider_configuration
from .routes.tags import router as tags_router
from .routes.tasks import router as tasks_router
from .routes.annotations import router as annotations_router
from .routes.settings import router as settings_router
from .routes.knowledge import router as knowledge_router

try:
    from .services.agent import (
        AgentRunRegistry,
        create_agent_checkpointer,
        create_long_term_memory_store,
        get_agent_state_path,
    )
    from .routes.chat import ChatRunReplayStore, router as chat_router
except ModuleNotFoundError:
    from .routes.chat_unavailable import router as chat_router

    _AGENT_IMPORT_AVAILABLE = False
else:
    _AGENT_IMPORT_AVAILABLE = True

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


def _close_optional(resource) -> None:
    if resource is not None:
        try:
            resource.close()
        except Exception:
            logger.exception("Failed to close an optional Agent resource")


def _initialize_optional_agent_components(app: FastAPI) -> None:
    """Initialize Chat/Agent state without crossing the core startup boundary."""
    if not _AGENT_IMPORT_AVAILABLE:
        app.state.agent_checkpointer = None
        app.state.agent_store = None
        app.state.agent_run_registry = None
        app.state.chat_run_replay_store = None
        app.state.component_statuses["agent"] = component_state(
            "unavailable", required=False, reason=AGENT_DEPENDENCIES_UNAVAILABLE
        )
        app.state.component_statuses["replay"] = component_state(
            "unavailable", required=False, reason=AGENT_DEPENDENCIES_UNAVAILABLE
        )
        logger.warning("Optional Agent dependencies are unavailable; Chat is degraded")
        return

    checkpointer = None
    store = None
    registry = None
    try:
        checkpointer = create_agent_checkpointer()
        checkpointer.saver
        store = create_long_term_memory_store()
        store.store
        registry = AgentRunRegistry()
    except Exception:
        logger.exception("Optional Agent runtime initialization failed; Chat is degraded")
        _close_optional(registry)
        _close_optional(store)
        _close_optional(checkpointer)
        app.state.agent_checkpointer = None
        app.state.agent_store = None
        app.state.agent_run_registry = None
        app.state.component_statuses["agent"] = component_state(
            "unavailable", required=False, reason=AGENT_RUNTIME_UNAVAILABLE
        )
    else:
        app.state.agent_checkpointer = checkpointer
        app.state.agent_store = store
        app.state.agent_run_registry = registry
        app.state.component_statuses["agent"] = component_state("ready", required=False)

    replay_store = None
    try:
        replay_store = ChatRunReplayStore(get_agent_state_path())
    except Exception:
        logger.exception("Optional Chat replay initialization failed; Chat is degraded")
        _close_optional(replay_store)
        app.state.chat_run_replay_store = None
        app.state.component_statuses["replay"] = component_state(
            "unavailable", required=False, reason=AGENT_STATE_UNAVAILABLE
        )
    else:
        app.state.chat_run_replay_store = replay_store
        app.state.component_statuses["replay"] = component_state("ready", required=False)


def _provider_configuration_is_ready() -> bool:
    """Validate the authoritative visual Provider chain without network traffic."""
    from .database import SessionLocal as current_session_local

    db = current_session_local()
    try:
        validate_stored_provider_configuration(db)
    except ProviderConfigError:
        return False
    finally:
        db.close()
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_sensitive_logging_filter()
    app.state.component_statuses = {
        "core_database": component_state("initializing", required=True),
        "provider_configuration": component_state("initializing", required=True),
        "agent": component_state("initializing", required=False),
        "replay": component_state("initializing", required=False),
    }
    app.state.ws_manager = ws_manager
    app.state.progress_broadcaster = ws_manager.broadcast_sync
    logger.info("Initializing core database...")
    init_db()
    app.state.component_statuses["core_database"] = component_state("ready", required=True)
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
    if _provider_configuration_is_ready():
        app.state.component_statuses["provider_configuration"] = component_state(
            "ready", required=True
        )
        logger.info("Core database and Provider configuration initialized successfully")
    else:
        app.state.component_statuses["provider_configuration"] = component_state(
            "unavailable", required=True, reason=PROVIDER_CONFIGURATION_UNAVAILABLE
        )
        logger.warning("Provider configuration is unavailable; readiness will reject traffic")
    _initialize_optional_agent_components(app)
    ws_manager.startup(asyncio.get_running_loop())
    try:
        yield
    finally:
        await ws_manager.shutdown()
        _close_optional(app.state.agent_run_registry)
        _close_optional(app.state.agent_checkpointer)
        _close_optional(app.state.agent_store)
        _close_optional(app.state.chat_run_replay_store)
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
app.add_middleware(SettingsRequestBodyLimitMiddleware)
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
    from .services.authoritative_settings import initialize_authoritative_settings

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

    except Exception as e:
        logger.error(f"Error initializing default data: {e}")
        db.rollback()
        raise
    finally:
        db.close()

    seed_db: Session = SessionLocal()
    try:
        if initialize_authoritative_settings(seed_db):
            logger.info("Initialized or upgraded authoritative settings")
    except Exception as e:
        logger.error(f"Error initializing authoritative settings: {e}")
        seed_db.rollback()
        raise
    finally:
        seed_db.close()


@app.get("/api/health")
async def health_check(request: Request):
    return _readiness_response(request.app)


@app.get("/api/health/live")
async def liveness_check():
    return {"status": "alive"}


@app.get("/api/health/ready")
async def readiness_check(request: Request):
    return _readiness_response(request.app)


def _readiness_response(target_app: FastAPI) -> JSONResponse:
    components: ComponentStatuses = dict(target_app.state.component_statuses)
    if _provider_configuration_is_ready():
        components["provider_configuration"] = component_state("ready", required=True)
    else:
        components["provider_configuration"] = component_state(
            "unavailable", required=True, reason=PROVIDER_CONFIGURATION_UNAVAILABLE
        )
    target_app.state.component_statuses["provider_configuration"] = components[
        "provider_configuration"
    ]
    status = readiness_status(components)
    return JSONResponse(
        status_code=503 if status == "not_ready" else 200,
        content={"status": status, "components": components},
    )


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
    normalized_origins = normalize_allowed_origins(CORS_ALLOWED_ORIGINS)
    if not is_trusted_request_origin(websocket.scope, normalized_origins):
        await websocket.close(code=1008, reason="Request origin is not trusted")
        return

    from .database import SessionLocal as current_session_local

    db = current_session_local()
    try:
        task_exists = TaskManager.get_task(db, task_id) is not None
    finally:
        db.close()
    if not task_exists:
        await websocket.close(code=1008, reason="Task does not exist")
        return

    try:
        await ws_manager.connect(websocket, task_id)
    except ConnectionCapacityError:
        await websocket.close(code=1013, reason="WebSocket capacity reached")
        return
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
