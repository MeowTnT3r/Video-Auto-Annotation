"""Agent service foundations shared by the P2 conversation features."""

from .checkpoint import (
    AgentStateCheckpointer,
    DEFAULT_AGENT_STATE_PATH,
    create_agent_checkpointer,
    get_agent_state_path,
)
from .cancellation import AgentGenerationCancelled, AgentRunRegistry
from .foundation import ChatModel, build_minimal_agent_graph
from .events import (
    AgentStreamErrorCode,
    CHAT_MODEL_UNAVAILABLE_CODE,
    INTERNAL_STREAM_ERROR_CODE,
    TOOL_FAILURE_CODE,
)
from .openai_model import OpenAIStreamingChatModel
from .openai_model import OpenAISupervisorChatModel
from .material_matching import (
    StoryboardQuery,
    build_material_matching_subgraph,
)
from .retrieval_tools import RetrievalToolError, RetrievalToolSet
from .service import (
    AgentService,
    ChatModelUnavailableError,
    ChatTurn,
    ConversationState,
    StreamingChatModel,
    build_agent_service,
)
from .settings_tools import SettingsTagToolError, SettingsTagToolSet
from .supervisor import (
    AgentRoute,
    MAX_TOOL_STEPS,
    SupervisorChatModel,
    ToolCall,
    build_supervisor_agent_service,
    parse_agent_route,
)
from .store import (
    DEFAULT_MEMORY_NAMESPACE,
    LongTermMemoryStore,
    create_long_term_memory_store,
    recall_memories,
    write_memory,
)
from .task_tools import TaskToolError, TaskToolSet, ToolSpec

__all__ = [
    "AgentService",
    "AgentRoute",
    "AgentGenerationCancelled",
    "AgentRunRegistry",
    "AgentStateCheckpointer",
    "AgentStreamErrorCode",
    "ChatModel",
    "ChatModelUnavailableError",
    "CHAT_MODEL_UNAVAILABLE_CODE",
    "ChatTurn",
    "ConversationState",
    "DEFAULT_MEMORY_NAMESPACE",
    "DEFAULT_AGENT_STATE_PATH",
    "LongTermMemoryStore",
    "INTERNAL_STREAM_ERROR_CODE",
    "MAX_TOOL_STEPS",
    "OpenAISupervisorChatModel",
    "StoryboardQuery",
    "RetrievalToolError",
    "RetrievalToolSet",
    "SettingsTagToolError",
    "SettingsTagToolSet",
    "OpenAIStreamingChatModel",
    "StreamingChatModel",
    "SupervisorChatModel",
    "TaskToolError",
    "TaskToolSet",
    "ToolCall",
    "ToolSpec",
    "TOOL_FAILURE_CODE",
    "build_agent_service",
    "build_material_matching_subgraph",
    "build_minimal_agent_graph",
    "build_supervisor_agent_service",
    "create_agent_checkpointer",
    "create_long_term_memory_store",
    "get_agent_state_path",
    "parse_agent_route",
    "recall_memories",
    "write_memory",
]
