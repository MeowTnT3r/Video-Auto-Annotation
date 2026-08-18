import type { ChatFailureKind, ChatMessage, ChatMessageStatus } from '@/stores/chat'
import { isSensitiveField } from '@/utils/chatToolPresentation'

export const CHAT_HISTORY_STORAGE_KEY = 'video-auto-annotation.chat-history'
export const CHAT_HISTORY_VERSION = 1
export const CHAT_HISTORY_LIMITS = {
  conversations: 12,
  messagesPerConversation: 80,
} as const

export interface ChatConversation {
  id: string
  title: string
  updatedAt: string
  threadId?: string
  messages: ChatMessage[]
}

export interface ChatHistoryState {
  currentConversationId?: string
  conversations: ChatConversation[]
}

interface PersistedChatMessage {
  id: string
  role: ChatMessage['role']
  text: string
  status: ChatMessageStatus
  runId: string
  threadId?: string
  requestText?: string
  errorKind?: ChatFailureKind
  error?: string
}

interface PersistedChatConversation {
  id: string
  title: string
  updatedAt: string
  threadId?: string
  messages: PersistedChatMessage[]
}

interface PersistedChatHistory {
  version: typeof CHAT_HISTORY_VERSION
  currentConversationId?: string
  conversations: PersistedChatConversation[]
}

const MESSAGE_STATUSES = new Set<ChatMessageStatus>([
  'complete',
  'streaming',
  'incomplete',
  'cancelled',
])
const FAILURE_KINDS = new Set<ChatFailureKind>([
  'model_unavailable',
  'tool_failure',
  'network',
  'protocol',
  'server',
  'cancelled',
])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function optionalString(value: unknown) {
  return value === undefined || typeof value === 'string'
}

export function compareRecentConversations(
  first: { updatedAt: string, id: string },
  second: { updatedAt: string, id: string },
) {
  return second.updatedAt.localeCompare(first.updatedAt) || first.id.localeCompare(second.id)
}

function redactPersistedText(text: string) {
  return text
    .replace(
      /(\b([A-Za-z][A-Za-z0-9_-]*)["']?\s*[:=]\s*["']?)([^\r\n,，;；}]+)/gu,
      (match, prefix: string, key: string) => isSensitiveField(key) ? `${prefix}***` : match,
    )
    .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/giu, 'Bearer ***')
    .replace(/\bsk-[A-Za-z0-9_-]{8,}\b/gu, '***')
}

function parseMessage(value: unknown): ChatMessage | undefined {
  if (!isRecord(value)
    || typeof value.id !== 'string'
    || (value.role !== 'user' && value.role !== 'assistant')
    || typeof value.text !== 'string'
    || typeof value.status !== 'string'
    || !MESSAGE_STATUSES.has(value.status as ChatMessageStatus)
    || typeof value.runId !== 'string'
    || !optionalString(value.threadId)
    || !optionalString(value.requestText)
    || !optionalString(value.error)
    || (value.errorKind !== undefined
      && (typeof value.errorKind !== 'string'
        || !FAILURE_KINDS.has(value.errorKind as ChatFailureKind)))) return undefined

  return {
    id: value.id,
    role: value.role,
    text: value.text,
    status: value.status as ChatMessageStatus,
    runId: value.runId,
    toolCalls: [],
    ...(typeof value.threadId === 'string' ? { threadId: value.threadId } : {}),
    ...(typeof value.requestText === 'string' ? { requestText: value.requestText } : {}),
    ...(typeof value.errorKind === 'string'
      ? { errorKind: value.errorKind as ChatFailureKind }
      : {}),
    ...(typeof value.error === 'string' ? { error: value.error } : {}),
  }
}

function parseConversation(value: unknown): ChatConversation | undefined {
  if (!isRecord(value)
    || typeof value.id !== 'string'
    || typeof value.title !== 'string'
    || typeof value.updatedAt !== 'string'
    || !Number.isFinite(Date.parse(value.updatedAt))
    || !optionalString(value.threadId)
    || !Array.isArray(value.messages)) return undefined

  const messages = value.messages.map(parseMessage)
  if (messages.some((message) => message === undefined)) return undefined
  return {
    id: value.id,
    title: value.title,
    updatedAt: value.updatedAt,
    messages: (messages as ChatMessage[]).slice(-CHAT_HISTORY_LIMITS.messagesPerConversation),
    ...(typeof value.threadId === 'string' ? { threadId: value.threadId } : {}),
  }
}

function persistedMessage(message: ChatMessage): PersistedChatMessage {
  return {
    id: message.id,
    role: message.role,
    text: redactPersistedText(message.text),
    status: message.status,
    runId: message.runId,
    ...(message.threadId ? { threadId: message.threadId } : {}),
    ...(message.requestText ? { requestText: redactPersistedText(message.requestText) } : {}),
    ...(message.errorKind ? { errorKind: message.errorKind } : {}),
    ...(message.error ? { error: redactPersistedText(message.error) } : {}),
  }
}

function boundedConversations(conversations: ChatConversation[]) {
  return [...conversations]
    .sort(compareRecentConversations)
    .slice(0, CHAT_HISTORY_LIMITS.conversations)
}

export function loadChatHistory(storage: Storage = localStorage): ChatHistoryState {
  try {
    const raw = storage.getItem(CHAT_HISTORY_STORAGE_KEY)
    if (!raw) return { conversations: [] }
    const value = JSON.parse(raw) as unknown
    if (!isRecord(value)
      || value.version !== CHAT_HISTORY_VERSION
      || !optionalString(value.currentConversationId)
      || !Array.isArray(value.conversations)) return { conversations: [] }

    const conversations = value.conversations.map(parseConversation)
    if (conversations.some((conversation) => conversation === undefined)) {
      return { conversations: [] }
    }
    const bounded = boundedConversations(conversations as ChatConversation[])
    const currentConversationId = typeof value.currentConversationId === 'string'
      && bounded.some((conversation) => conversation.id === value.currentConversationId)
      ? value.currentConversationId
      : undefined
    return {
      conversations: bounded,
      ...(currentConversationId ? { currentConversationId } : {}),
    }
  } catch {
    return { conversations: [] }
  }
}

export function saveChatHistory(state: ChatHistoryState, storage: Storage = localStorage) {
  try {
    const conversations = boundedConversations(state.conversations)
    const payload: PersistedChatHistory = {
      version: CHAT_HISTORY_VERSION,
      conversations: conversations.map((conversation) => ({
        id: conversation.id,
        title: redactPersistedText(conversation.title),
        updatedAt: conversation.updatedAt,
        ...(conversation.threadId ? { threadId: conversation.threadId } : {}),
        messages: conversation.messages
          .slice(-CHAT_HISTORY_LIMITS.messagesPerConversation)
          .map(persistedMessage),
      })),
      ...(state.currentConversationId
        && conversations.some((conversation) => conversation.id === state.currentConversationId)
        ? { currentConversationId: state.currentConversationId }
        : {}),
    }
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify(payload))
  } catch {
    // Storage can be unavailable or full. Chat remains usable in memory.
  }
}

export function clearChatHistory(storage: Storage = localStorage) {
  try {
    storage.removeItem(CHAT_HISTORY_STORAGE_KEY)
  } catch {
    // Storage failures must not block a fresh in-memory conversation.
  }
}
