"""Agent service foundations shared by the P2 conversation features."""

from ...input_limits import (
    AgentInputValidationError,
    MAX_CHAT_MESSAGE_BYTES,
    MAX_CHAT_MESSAGE_CHARS,
    MAX_MEMORY_KEY_CHARS,
    MAX_MEMORY_ITEMS_PER_NAMESPACE,
    MAX_MEMORY_NAMESPACE_SEGMENT_CHARS,
    MAX_MEMORY_TEXT_BYTES,
    MAX_MEMORY_TEXT_CHARS,
    MAX_MEMORY_WRITES_PER_TURN,
    MAX_RECALLED_MEMORY_BYTES,
    MAX_RECALLED_MEMORY_ITEMS,
    MAX_THREAD_ID_CHARS,
)

from .checkpoint import (
    AgentStateCheckpointer,
    CheckpointRecoveryStatus,
    CheckpointRetentionPolicy,
    DEFAULT_AGENT_STATE_PATH,
    MAX_CONVERSATION_CHECKPOINTS_PER_THREAD,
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
    MAX_CONVERSATION_CONTEXT_CHARS,
    MAX_CONVERSATION_CONTEXT_MESSAGES,
    StreamingChatModel,
    build_agent_service,
)
from .settings_tools import SettingsTagToolError, SettingsTagToolSet
from .supervisor import (
    AgentRoute,
    MAX_MODEL_CONTEXT_CHARS,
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
    "AgentInputValidationError",
    "AgentRunRegistry",
    "AgentStateCheckpointer",
    "CheckpointRecoveryStatus",
    "CheckpointRetentionPolicy",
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
    "MAX_CHAT_MESSAGE_BYTES",
    "MAX_CHAT_MESSAGE_CHARS",
    "MAX_CONVERSATION_CONTEXT_CHARS",
    "MAX_CONVERSATION_CONTEXT_MESSAGES",
    "MAX_CONVERSATION_CHECKPOINTS_PER_THREAD",
    "MAX_MEMORY_KEY_CHARS",
    "MAX_MEMORY_ITEMS_PER_NAMESPACE",
    "MAX_MEMORY_NAMESPACE_SEGMENT_CHARS",
    "MAX_MEMORY_TEXT_BYTES",
    "MAX_MEMORY_TEXT_CHARS",
    "MAX_MEMORY_WRITES_PER_TURN",
    "MAX_MODEL_CONTEXT_CHARS",
    "MAX_RECALLED_MEMORY_BYTES",
    "MAX_RECALLED_MEMORY_ITEMS",
    "MAX_THREAD_ID_CHARS",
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
