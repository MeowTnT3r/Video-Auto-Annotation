import { defineStore } from 'pinia'
import { computed, reactive, ref } from 'vue'

import { chatApi } from '@/api'
import {
  ChatProtocolError,
  ChatRequestError,
  ChatStreamInterruptedError,
  streamChat,
} from '@/services/chatStream'
import {
  CHAT_HISTORY_LIMITS,
  clearChatHistory,
  compareRecentConversations,
  loadChatHistory,
  saveChatHistory,
} from '@/services/chatHistory'
import type { ChatConversation, ChatFolder } from '@/services/chatHistory'
import type { ChatSseEvent } from '@/types'
import {
  redactSensitiveData,
  summarizeToolArguments,
  summarizeToolResult,
  toolLabel,
  toolResultFailed,
} from '@/utils/chatToolPresentation'

export type ChatMessageStatus = 'complete' | 'streaming' | 'incomplete' | 'cancelled'
export type ChatToolCallStatus = 'running' | 'succeeded' | 'failed'
export type ChatFailureKind =
  | 'model_unavailable'
  | 'tool_failure'
  | 'network'
  | 'protocol'
  | 'server'
  | 'cancelled'

export interface ChatToolCall {
  id: string
  name: string
  label: string
  status: ChatToolCallStatus
  arguments: Record<string, unknown>
  argumentSummary: string
  result?: Record<string, unknown>
  resultSummary: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  status: ChatMessageStatus
  runId: string
  toolCalls: ChatToolCall[]
  threadId?: string
  requestText?: string
  errorKind?: ChatFailureKind
  error?: string
}

const FAILURE_LABELS: Record<ChatFailureKind, string> = {
  model_unavailable: '对话 Provider 未配置',
  tool_failure: '工具执行失败',
  network: '网络连接失败',
  protocol: '对话协议错误',
  server: '对话服务错误',
  cancelled: '用户已停止',
}

function classifyCaughtError(error: unknown): { kind: ChatFailureKind, message: string } {
  if (error instanceof ChatProtocolError) return { kind: 'protocol', message: error.message }
  if (error instanceof ChatStreamInterruptedError || error instanceof TypeError) {
    return {
      kind: 'network',
      message: error instanceof Error ? error.message : '对话网络连接失败。',
    }
  }
  if (error instanceof ChatRequestError) return { kind: 'server', message: error.message }
  return {
    kind: 'server',
    message: error instanceof Error ? error.message : '对话连接发生未知错误。',
  }
}

function matchingToolCall(
  message: ChatMessage,
  event: Extract<ChatSseEvent, { type: 'tool_call_result' }>,
) {
  const running = message.toolCalls.filter(
    (item) => item.name === event.name && item.status === 'running',
  )
  const data = typeof event.result.data === 'object'
    && event.result.data !== null
    && !Array.isArray(event.result.data)
    ? event.result.data as Record<string, unknown>
    : undefined
  const resultQuery = data?.query
  if (typeof resultQuery === 'string') {
    const queryMatch = running.find((item) => item.arguments.query === resultQuery)
    if (queryMatch) return queryMatch
  }
  return running[0]
}

export const useChatStore = defineStore('chat', () => {
  const restoredHistory = loadChatHistory()
  const conversations = ref<ChatConversation[]>(restoredHistory.conversations)
  const folders = ref<ChatFolder[]>(restoredHistory.folders)
  const currentConversationId = ref(restoredHistory.currentConversationId)
  const restoredConversation = conversations.value.find(
    (conversation) => conversation.id === currentConversationId.value,
  )
  const threadId = ref<string | undefined>(restoredConversation?.threadId)
  const messages = ref<ChatMessage[]>(restoredConversation?.messages ?? [])
  const pendingFolderId = ref<string>()
  const activeRuns = reactive(new Map<string, { runId: string, threadId: string, stopping: boolean }>())
  const feedback = reactive(new Map<string, { error: string, notice: string }>())
  const persistenceFailed = ref(false)
  const activeRunId = computed(() => currentConversationId.value
    ? activeRuns.get(currentConversationId.value)?.runId
    : undefined)
  const isStopping = computed(() => currentConversationId.value
    ? Boolean(activeRuns.get(currentConversationId.value)?.stopping)
    : false)
  const isRunning = computed(() => activeRunId.value !== undefined)
  const hasRunningConversations = computed(() => activeRuns.size > 0)
  const visibleError = computed(() => currentConversationId.value
    ? feedback.get(currentConversationId.value)?.error ?? ''
    : '')
  const visibleNotice = computed(() => currentConversationId.value
    ? feedback.get(currentConversationId.value)?.notice ?? ''
    : '')
  const currentFolderId = computed(() => {
    if (!currentConversationId.value) return pendingFolderId.value
    return conversations.value.find((item) => item.id === currentConversationId.value)?.folderId
  })
  const activeMessage = computed(() => messages.value.find(
    (message) => message.role === 'assistant' && message.runId === activeRunId.value,
  ))
  const canStop = computed(() => Boolean(activeMessage.value?.threadId) && !isStopping.value)
  const recentConversations = computed(() => [...conversations.value].sort(compareRecentConversations))
  const replayStates = new Map<string, {
    preservedText: string
    receivedDelta: boolean
    receivedFinal: boolean
  }>()
  let lastUpdatedAt = conversations.value.reduce(
    (latest, conversation) => Math.max(latest, Date.parse(conversation.updatedAt) || 0),
    0,
  )
  let lastPosition = conversations.value.reduce(
    (latest, conversation) => Math.max(
      latest,
      Number.isFinite(conversation.position)
        ? conversation.position!
        : Date.parse(conversation.updatedAt) || 0,
    ),
    0,
  )

  function nextUpdatedAt() {
    lastUpdatedAt = Math.max(Date.now(), lastUpdatedAt + 1)
    return new Date(lastUpdatedAt).toISOString()
  }

  function saveHistory() {
    const saved = saveChatHistory({
      currentConversationId: currentConversationId.value,
      conversations: conversations.value,
      folders: folders.value,
    })
    persistenceFailed.value = !saved
  }

  function nextPosition() {
    lastPosition = Math.max(Date.now(), lastPosition + 1)
    return lastPosition
  }

  function setFeedback(conversationId: string, error = '', notice = '') {
    feedback.set(conversationId, { error, notice })
  }

  function persistCurrentConversation() {
    const id = currentConversationId.value
    if (!id) {
      saveHistory()
      return
    }
    if (messages.value.length > CHAT_HISTORY_LIMITS.messagesPerConversation) {
      messages.value = messages.value.slice(-CHAT_HISTORY_LIMITS.messagesPerConversation)
    }
    const existing = conversations.value.find((conversation) => conversation.id === id)
    const firstUserMessage = messages.value.find((message) => message.role === 'user')
    const title = existing?.title || firstUserMessage?.text.trim().slice(0, 40) || '新对话'
    if (existing) {
      existing.title = title
      existing.threadId = threadId.value
      existing.messages = messages.value
      existing.updatedAt = nextUpdatedAt()
    } else {
      conversations.value.push({
        id,
        title,
        updatedAt: nextUpdatedAt(),
        threadId: threadId.value,
        messages: messages.value,
      })
    }
    conversations.value = [...conversations.value].sort(compareRecentConversations)
    saveHistory()
  }

  let recoveredInterruptedRun = false
  for (const conversation of conversations.value) {
    for (const message of conversation.messages) {
      if (message.role !== 'assistant' || message.status !== 'streaming') continue
      message.status = 'incomplete'
      message.errorKind = 'network'
      message.error = '页面刷新后，原回答连接已中断。'
      recoveredInterruptedRun = true
    }
  }
  if (recoveredInterruptedRun) saveHistory()

  function persistConversation(conversationId: string) {
    const conversation = conversations.value.find((item) => item.id === conversationId)
    if (!conversation) return
    const firstUserMessage = conversation.messages.find((message) => message.role === 'user')
    conversation.title = conversation.title || firstUserMessage?.text.trim().slice(0, 40) || '新对话'
    conversation.updatedAt = nextUpdatedAt()
    conversations.value = [...conversations.value]
    saveHistory()
  }

  function applyEvent(conversationId: string, message: ChatMessage, event: ChatSseEvent) {
    const replayState = replayStates.get(message.runId)
    const conversation = conversations.value.find((item) => item.id === conversationId)
    if (conversation) conversation.threadId = event.thread_id
    if (currentConversationId.value === conversationId) threadId.value = event.thread_id
    message.threadId = event.thread_id
    if (event.type === 'text_delta') {
      if (replayState && !replayState.receivedDelta) {
        message.text = event.delta
        replayState.receivedDelta = true
      } else {
        message.text += event.delta
      }
    }
    if (event.type === 'final_answer') {
      message.text = event.text
      if (replayState) replayState.receivedFinal = true
    }
    if (event.type === 'tool_call_start') {
      const safeArguments = redactSensitiveData(event.arguments) as Record<string, unknown>
      message.toolCalls.push({
        id: `${message.runId}:tool:${event.sequence}`,
        name: event.name,
        label: toolLabel(event.name),
        status: 'running',
        arguments: safeArguments,
        argumentSummary: summarizeToolArguments(event.name, safeArguments),
        resultSummary: '正在执行',
      })
    }
    if (event.type === 'tool_call_result') {
      const tool = matchingToolCall(message, event)
      if (tool) {
        const safeResult = redactSensitiveData(event.result) as Record<string, unknown>
        tool.result = safeResult
        tool.status = toolResultFailed(safeResult) ? 'failed' : 'succeeded'
        tool.resultSummary = summarizeToolResult(safeResult)
      }
    }
    if (event.type === 'error') {
      message.error = event.message
      message.errorKind = event.code === 'chat_model_unavailable'
        ? 'model_unavailable'
        : event.code === 'tool_failure'
          ? 'tool_failure'
          : 'server'
      setFeedback(conversationId, event.message)
    }
    if (!replayState || event.type === 'final_answer') persistConversation(conversationId)
  }

  async function executeRun(conversationId: string, currentAssistantMessage: ChatMessage) {
    if (currentAssistantMessage.role !== 'assistant'
      || !currentAssistantMessage.requestText
      || !currentAssistantMessage.threadId) return false
    const text = currentAssistantMessage.requestText
    const runId = currentAssistantMessage.runId
    const requestThreadId = currentAssistantMessage.threadId
    const replayState = replayStates.get(runId)
    let receivedFinalAnswer = false
    activeRuns.set(conversationId, { runId, threadId: requestThreadId, stopping: false })
    setFeedback(conversationId)

    try {
      const result = await streamChat(
        {
          message: text,
          run_id: runId,
          thread_id: requestThreadId,
        },
        (event) => {
          if (event.type === 'final_answer') receivedFinalAnswer = true
          applyEvent(conversationId, currentAssistantMessage, event)
        },
        globalThis.fetch,
        replayState ? `${requestThreadId}:${runId}:0` : undefined,
      )
      const conversation = conversations.value.find((item) => item.id === conversationId)
      if (conversation) conversation.threadId = result.threadId
      if (currentConversationId.value === conversationId) threadId.value = result.threadId
      if (result.reason === 'cancelled') {
        currentAssistantMessage.status = 'cancelled'
        currentAssistantMessage.error = undefined
        currentAssistantMessage.errorKind = 'cancelled'
        setFeedback(conversationId, '', '当前回答已停止，已保留收到的内容。')
      } else {
        if (!currentAssistantMessage.error && !receivedFinalAnswer) {
          currentAssistantMessage.error = '本轮回答未完整结束：未返回权威正文。'
          currentAssistantMessage.errorKind = 'server'
        }
        currentAssistantMessage.status = currentAssistantMessage.error ? 'incomplete' : 'complete'
      }
    } catch (error) {
      const failure = classifyCaughtError(error)
      currentAssistantMessage.status = 'incomplete'
      currentAssistantMessage.errorKind = failure.kind
      currentAssistantMessage.error = failure.message
      setFeedback(conversationId, currentAssistantMessage.error)
    } finally {
      const replayState = replayStates.get(runId)
      if (replayState
        && !replayState.receivedFinal
        && replayState.preservedText.length > currentAssistantMessage.text.length) {
        currentAssistantMessage.text = replayState.preservedText
      }
      replayStates.delete(runId)
      activeRuns.delete(conversationId)
      persistConversation(conversationId)
    }
    return true
  }

  async function send(source: string) {
    const text = source.trim()
    if (!text || isRunning.value) return false

    const runId = crypto.randomUUID()
    const requestThreadId = threadId.value ?? runId
    threadId.value = requestThreadId
    if (!currentConversationId.value) {
      currentConversationId.value = requestThreadId
      conversations.value.push({
        id: requestThreadId,
        title: text.slice(0, 40) || '新对话',
        updatedAt: nextUpdatedAt(),
        position: nextPosition(),
        threadId: requestThreadId,
        ...(pendingFolderId.value ? { folderId: pendingFolderId.value } : {}),
        messages: messages.value,
      })
      pendingFolderId.value = undefined
    }
    const conversationId = currentConversationId.value
    const conversation = conversations.value.find((item) => item.id === conversationId)
    if (conversation) conversation.position = nextPosition()
    const userMessage: ChatMessage = {
      id: `${runId}:user`,
      role: 'user',
      text,
      status: 'complete',
      runId,
      toolCalls: [],
    }
    const assistantMessage: ChatMessage = {
      id: `${runId}:assistant`,
      role: 'assistant',
      text: '',
      status: 'streaming',
      runId,
      toolCalls: [],
      requestText: text,
      threadId: requestThreadId,
    }
    messages.value.push(userMessage, assistantMessage)
    persistCurrentConversation()
    const currentAssistantMessage = messages.value[messages.value.length - 1]
    if (!currentAssistantMessage) return false
    return executeRun(conversationId, currentAssistantMessage)
  }

  function canRetry(message: ChatMessage) {
    return message.role === 'assistant'
      && message.status === 'incomplete'
      && message.errorKind !== 'model_unavailable'
      && Boolean(message.threadId && message.requestText)
      && !isRunning.value
  }

  async function cancelActive() {
    const message = activeMessage.value
    const conversationId = currentConversationId.value
    const activeRun = conversationId ? activeRuns.get(conversationId) : undefined
    if (!conversationId || !activeRun || !message?.threadId || activeRun.stopping) return false
    activeRun.stopping = true
    setFeedback(conversationId, '', '正在请求停止当前回答。')
    try {
      const response = await chatApi.cancel({ thread_id: message.threadId })
      if (!response.data.cancelled) {
        activeRun.stopping = false
        setFeedback(conversationId, '当前回答已经结束或不再可取消。')
        return false
      }
      setFeedback(conversationId, '', '已发送停止请求，正在等待当前回答结束。')
      return true
    } catch (error) {
      activeRun.stopping = false
      setFeedback(
        conversationId,
        error instanceof Error ? error.message : '停止当前回答失败。',
      )
      return false
    }
  }

  async function retry(runId: string) {
    if (isRunning.value) return false
    const conversationId = currentConversationId.value
    if (!conversationId) return false
    const message = messages.value.find((item) => item.role === 'assistant' && item.runId === runId)
    if (!message || !canRetry(message) || !message.threadId || !message.requestText) return false

    replayStates.set(message.runId, {
      preservedText: message.text,
      receivedDelta: false,
      receivedFinal: false,
    })
    message.toolCalls = []
    message.status = 'streaming'
    message.error = undefined
    message.errorKind = undefined
    persistCurrentConversation()
    return executeRun(conversationId, message)
  }

  function newConversation(folderId?: string) {
    if (folderId && !folders.value.some((folder) => folder.id === folderId)) return false
    currentConversationId.value = undefined
    threadId.value = undefined
    messages.value = []
    pendingFolderId.value = folderId
    saveHistory()
    return true
  }

  function selectConversation(id: string) {
    const conversation = conversations.value.find((item) => item.id === id)
    if (!conversation) return false
    currentConversationId.value = conversation.id
    threadId.value = conversation.threadId
    messages.value = conversation.messages
    pendingFolderId.value = undefined
    saveHistory()
    return true
  }

  function deleteConversation(id: string) {
    if (activeRuns.has(id)) return false
    const index = conversations.value.findIndex((item) => item.id === id)
    if (index < 0) return false
    conversations.value.splice(index, 1)
    if (currentConversationId.value === id) {
      const next = [...conversations.value].sort(compareRecentConversations)[0]
      currentConversationId.value = next?.id
      threadId.value = next?.threadId
      messages.value = next?.messages ?? []
    }
    feedback.delete(id)
    saveHistory()
    return true
  }

  function createFolder(source: string) {
    const name = source.trim()
    if (!name) return false
    folders.value.push({ id: crypto.randomUUID(), name: name.slice(0, 60), createdAt: new Date().toISOString() })
    saveHistory()
    return true
  }

  function deleteFolder(id: string) {
    const index = folders.value.findIndex((folder) => folder.id === id)
    if (index < 0) return false
    folders.value.splice(index, 1)
    for (const conversation of conversations.value) {
      if (conversation.folderId === id) conversation.folderId = undefined
    }
    if (pendingFolderId.value === id) pendingFolderId.value = undefined
    saveHistory()
    return true
  }

  function moveConversationToFolder(conversationId: string, folderId?: string) {
    const conversation = conversations.value.find((item) => item.id === conversationId)
    if (!conversation || (folderId && !folders.value.some((folder) => folder.id === folderId))) return false
    conversation.folderId = folderId
    conversation.position = nextPosition()
    saveHistory()
    return true
  }

  function reorderConversation(conversationId: string, targetId: string, folderId?: string) {
    const conversation = conversations.value.find((item) => item.id === conversationId)
    const target = conversations.value.find((item) => item.id === targetId)
    if (!conversation || !target || target.folderId !== folderId) return false
    conversation.folderId = folderId
    const ordered = conversationsInFolder(folderId).filter((item) => item.id !== conversationId)
    const targetIndex = ordered.findIndex((item) => item.id === targetId)
    if (targetIndex < 0) return false
    ordered.splice(targetIndex, 0, conversation)
    lastPosition = nextPosition() + ordered.length
    ordered.forEach((item, index) => { item.position = lastPosition - index })
    saveHistory()
    return true
  }

  function conversationsInFolder(folderId?: string) {
    return recentConversations.value.filter((conversation) => conversation.folderId === folderId)
  }

  function isConversationRunning(id: string) {
    return activeRuns.has(id)
  }

  function clearLocalHistory() {
    if (hasRunningConversations.value) return false
    conversations.value = []
    folders.value = []
    currentConversationId.value = undefined
    threadId.value = undefined
    messages.value = []
    pendingFolderId.value = undefined
    feedback.clear()
    persistenceFailed.value = false
    clearChatHistory()
    return true
  }

  function failureLabel(kind?: ChatFailureKind) {
    return kind ? FAILURE_LABELS[kind] : '本轮回答未完整结束'
  }

  return {
    threadId,
    messages,
    recentConversations,
    folders,
    pendingFolderId,
    currentConversationId,
    currentFolderId,
    activeRunId,
    visibleError,
    visibleNotice,
    persistenceFailed,
    isRunning,
    hasRunningConversations,
    isStopping,
    canStop,
    send,
    cancelActive,
    retry,
    newConversation,
    selectConversation,
    deleteConversation,
    createFolder,
    deleteFolder,
    moveConversationToFolder,
    reorderConversation,
    conversationsInFolder,
    isConversationRunning,
    clearLocalHistory,
    canRetry,
    failureLabel,
  }
})
