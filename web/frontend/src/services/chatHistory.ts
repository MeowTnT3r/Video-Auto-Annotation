import type { ChatFailureKind, ChatMessage, ChatMessageStatus } from '@/stores/chat'
import { redactSecretText } from '@/utils/secretRedaction'

export const CHAT_HISTORY_STORAGE_KEY = 'video-auto-annotation.chat-history'
export const CHAT_HISTORY_VERSION = 1
export const CHAT_HISTORY_LIMITS = {
  messagesPerConversation: 80,
} as const

export interface ChatFolder {
  id: string
  name: string
  createdAt: string
}

export interface ChatConversation {
  id: string
  title: string
  updatedAt: string
  position?: number
  threadId?: string
  folderId?: string
  messages: ChatMessage[]
}

export interface ChatHistoryState {
  currentConversationId?: string
  conversations: ChatConversation[]
  folders: ChatFolder[]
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
  position?: number
  threadId?: string
  folderId?: string
  messages: PersistedChatMessage[]
}

interface PersistedChatHistory {
  version: typeof CHAT_HISTORY_VERSION
  currentConversationId?: string
  conversations: PersistedChatConversation[]
  folders?: ChatFolder[]
}

interface PersistedEnvelope {
  version: typeof CHAT_HISTORY_VERSION
  conversations: unknown[]
  currentConversationId?: unknown
  folders?: unknown
}

/**
 * 解析持久化载荷的信封（JSON + 版本 + conversations 数组）。
 * 返回 undefined 表示整包不可读：坏 JSON、版本不符或结构缺失。
 */
function decodePersistedEnvelope(raw: string): PersistedEnvelope | undefined {
  try {
    const value = JSON.parse(raw) as unknown
    if (!isRecord(value)
      || value.version !== CHAT_HISTORY_VERSION
      || !Array.isArray(value.conversations)) return undefined
    return {
      version: CHAT_HISTORY_VERSION,
      conversations: value.conversations,
      currentConversationId: value.currentConversationId,
      folders: value.folders,
    }
  } catch {
    return undefined
  }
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
  first: { updatedAt: string, id: string, position?: number },
  second: { updatedAt: string, id: string, position?: number },
) {
  const firstPosition = Number.isFinite(first.position) ? first.position! : Date.parse(first.updatedAt)
  const secondPosition = Number.isFinite(second.position) ? second.position! : Date.parse(second.updatedAt)
  return secondPosition - firstPosition || first.id.localeCompare(second.id)
}

function redactPersistedText(text: string) {
  return redactSecretText(text)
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

function parseConversation(
  value: unknown,
  { silent = false }: { silent?: boolean } = {},
): ChatConversation | undefined {
  if (!isRecord(value)
    || typeof value.id !== 'string'
    || typeof value.title !== 'string'
    || typeof value.updatedAt !== 'string'
    || !Number.isFinite(Date.parse(value.updatedAt))
    || (value.position !== undefined && (typeof value.position !== 'number' || !Number.isFinite(value.position)))
    || !optionalString(value.threadId)
    || !optionalString(value.folderId)
    || !Array.isArray(value.messages)) return undefined

  const messages: ChatMessage[] = []
  for (const entry of value.messages) {
    const message = parseMessage(entry)
    if (message) {
      messages.push(message)
    } else if (!silent) {
      console.warn(`[chatHistory] 跳过对话 ${value.id} 中无法解析的消息条目。`)
    }
  }
  return {
    id: value.id,
    title: value.title,
    updatedAt: value.updatedAt,
    ...(typeof value.position === 'number' ? { position: value.position } : {}),
    messages: messages.slice(-CHAT_HISTORY_LIMITS.messagesPerConversation),
    ...(typeof value.threadId === 'string' ? { threadId: value.threadId } : {}),
    ...(typeof value.folderId === 'string' ? { folderId: value.folderId } : {}),
  }
}

function parseFolder(value: unknown): ChatFolder | undefined {
  if (!isRecord(value)
    || typeof value.id !== 'string'
    || typeof value.name !== 'string'
    || !value.name.trim()
    || typeof value.createdAt !== 'string'
    || !Number.isFinite(Date.parse(value.createdAt))) return undefined
  return { id: value.id, name: value.name, createdAt: value.createdAt }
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

export function loadChatHistory(storage: Storage = localStorage): ChatHistoryState {
  let raw: string | null
  try {
    raw = storage.getItem(CHAT_HISTORY_STORAGE_KEY)
  } catch (error) {
    console.warn('[chatHistory] 读取本地聊天历史失败，已按空历史处理。', error)
    return { conversations: [], folders: [] }
  }
  if (!raw) return { conversations: [], folders: [] }

  const envelope = decodePersistedEnvelope(raw)
  if (!envelope) {
    console.warn('[chatHistory] 本地聊天历史无法解析（不是有效 JSON 或格式不受支持），已按空历史处理。')
    return { conversations: [], folders: [] }
  }
  const value = envelope

  const conversations: ChatConversation[] = []
  for (const entry of value.conversations) {
    const conversation = parseConversation(entry)
    if (conversation) conversations.push(conversation)
    else console.warn('[chatHistory] 跳过无法解析的本地对话条目。')
  }

  const folders: ChatFolder[] = []
  if (value.folders !== undefined && !Array.isArray(value.folders)) {
    console.warn('[chatHistory] 本地文件夹列表格式无效，已忽略全部文件夹。')
  }
  const folderEntries = Array.isArray(value.folders) ? value.folders : []
  for (const entry of folderEntries) {
    const folder = parseFolder(entry)
    if (folder) folders.push(folder)
    else console.warn('[chatHistory] 跳过无法解析的本地文件夹条目。')
  }

  const restoredConversations = conversations.sort(compareRecentConversations)
  const currentConversationId = typeof value.currentConversationId === 'string'
    && restoredConversations.some((conversation) => conversation.id === value.currentConversationId)
    ? value.currentConversationId
    : undefined
  return {
    conversations: restoredConversations,
    folders,
    ...(currentConversationId ? { currentConversationId } : {}),
  }
}

/**
 * True when the storage slot holds raw bytes this version cannot turn into any
 * conversation (broken JSON, unsupported envelope, or entries that all fail
 * validation). Overwriting such a payload with an empty state would destroy
 * data that a future version might still recover, so saves must not clear it.
 */
function storedHistoryIsUnrecoverable(storage: Storage): boolean {
  let raw: string | null
  try {
    raw = storage.getItem(CHAT_HISTORY_STORAGE_KEY)
  } catch (error) {
    console.warn('[chatHistory] 读取本地聊天历史失败，本次保存不保留旧数据。', error)
    return false
  }
  if (!raw) return false
  const envelope = decodePersistedEnvelope(raw)
  if (!envelope) return true
  if (envelope.conversations.length === 0) return false
  return envelope.conversations.every(
    (entry) => parseConversation(entry, { silent: true }) === undefined,
  )
}

export function saveChatHistory(state: ChatHistoryState, storage: Storage = localStorage): boolean {
  const conversations = [...state.conversations].sort(compareRecentConversations)
  if (conversations.length === 0 && storedHistoryIsUnrecoverable(storage)) {
    console.warn('[chatHistory] 存储中的原始历史数据无法解析，已跳过本次清空性写入以保留原始数据。')
    return true
  }
  const payload: PersistedChatHistory = {
    version: CHAT_HISTORY_VERSION,
    folders: state.folders,
    conversations: conversations.map((conversation) => ({
      id: conversation.id,
      title: redactPersistedText(conversation.title),
      updatedAt: conversation.updatedAt,
      ...(Number.isFinite(conversation.position) ? { position: conversation.position } : {}),
      ...(conversation.threadId ? { threadId: conversation.threadId } : {}),
      ...(conversation.folderId ? { folderId: conversation.folderId } : {}),
      messages: conversation.messages
        .slice(-CHAT_HISTORY_LIMITS.messagesPerConversation)
        .map(persistedMessage),
    })),
    ...(state.currentConversationId
      && conversations.some((conversation) => conversation.id === state.currentConversationId)
      ? { currentConversationId: state.currentConversationId }
      : {}),
  }
  try {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify(payload))
    return true
  } catch (error) {
    // Storage can be unavailable or full. Chat remains usable in memory.
    console.warn('[chatHistory] 聊天历史保存失败，本次更改仅保留在页面内存中。', error)
    return false
  }
}

export function clearChatHistory(storage: Storage = localStorage) {
  try {
    storage.removeItem(CHAT_HISTORY_STORAGE_KEY)
  } catch (error) {
    // Storage failures must not block a fresh in-memory conversation.
    console.warn('[chatHistory] 清除本地聊天历史失败。', error)
  }
}
