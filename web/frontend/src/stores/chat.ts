import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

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
import type { ChatConversation } from '@/services/chatHistory'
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
  const currentConversationId = ref(restoredHistory.currentConversationId)
  const restoredConversation = conversations.value.find(
    (conversation) => conversation.id === currentConversationId.value,
  )
  const threadId = ref<string | undefined>(restoredConversation?.threadId)
  const messages = ref<ChatMessage[]>(restoredConversation?.messages ?? [])
  const activeRunId = ref<string>()
  const visibleError = ref('')
  const visibleNotice = ref('')
  const isStopping = ref(false)
  const isRunning = computed(() => activeRunId.value !== undefined)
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

  function nextUpdatedAt() {
    lastUpdatedAt = Math.max(Date.now(), lastUpdatedAt + 1)
    return new Date(lastUpdatedAt).toISOString()
  }

  function saveHistory() {
    saveChatHistory({
      currentConversationId: currentConversationId.value,
      conversations: conversations.value,
    })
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
    conversations.value = [...conversations.value]
      .sort(compareRecentConversations)
      .slice(0, CHAT_HISTORY_LIMITS.conversations)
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

  function applyEvent(message: ChatMessage, event: ChatSseEvent) {
    const replayState = replayStates.get(message.runId)
    threadId.value = event.thread_id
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
      visibleError.value = event.message
    }
    if (!replayState || event.type === 'final_answer') persistCurrentConversation()
  }

  async function executeRun(currentAssistantMessage: ChatMessage) {
    if (currentAssistantMessage.role !== 'assistant'
      || !currentAssistantMessage.requestText
      || !currentAssistantMessage.threadId) return false
    const text = currentAssistantMessage.requestText
    const runId = currentAssistantMessage.runId
    const requestThreadId = currentAssistantMessage.threadId
    const replayState = replayStates.get(runId)
    let receivedFinalAnswer = false
    activeRunId.value = runId
    visibleError.value = ''
    visibleNotice.value = ''

    try {
      const result = await streamChat(
        {
          message: text,
          run_id: runId,
          thread_id: requestThreadId,
        },
        (event) => {
          if (event.type === 'final_answer') receivedFinalAnswer = true
          applyEvent(currentAssistantMessage, event)
        },
        globalThis.fetch,
        replayState ? `${requestThreadId}:${runId}:0` : undefined,
      )
      threadId.value = result.threadId
      if (result.reason === 'cancelled') {
        currentAssistantMessage.status = 'cancelled'
        currentAssistantMessage.error = undefined
        currentAssistantMessage.errorKind = 'cancelled'
        visibleError.value = ''
        visibleNotice.value = '当前回答已停止，已保留收到的内容。'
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
      visibleError.value = currentAssistantMessage.error
    } finally {
      const replayState = replayStates.get(runId)
      if (replayState
        && !replayState.receivedFinal
        && replayState.preservedText.length > currentAssistantMessage.text.length) {
        currentAssistantMessage.text = replayState.preservedText
      }
      replayStates.delete(runId)
      activeRunId.value = undefined
      isStopping.value = false
      persistCurrentConversation()
    }
    return true
  }

  async function send(source: string) {
    const text = source.trim()
    if (!text || isRunning.value) return false

    const runId = crypto.randomUUID()
    const requestThreadId = threadId.value ?? runId
    threadId.value = requestThreadId
    currentConversationId.value ??= requestThreadId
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
    return executeRun(currentAssistantMessage)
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
    if (!message?.threadId || !isRunning.value || isStopping.value) return false
    isStopping.value = true
    visibleError.value = ''
    visibleNotice.value = '正在请求停止当前回答。'
    try {
      const response = await chatApi.cancel({ thread_id: message.threadId })
      if (!response.data.cancelled) {
        isStopping.value = false
        visibleNotice.value = ''
        visibleError.value = '当前回答已经结束或不再可取消。'
        return false
      }
      visibleNotice.value = '已发送停止请求，正在等待当前回答结束。'
      return true
    } catch (error) {
      isStopping.value = false
      visibleNotice.value = ''
      visibleError.value = error instanceof Error ? error.message : '停止当前回答失败。'
      return false
    }
  }

  async function retry(runId: string) {
    if (isRunning.value) return false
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
    return executeRun(message)
  }

  function newConversation() {
    if (isRunning.value) return false
    persistCurrentConversation()
    currentConversationId.value = undefined
    threadId.value = undefined
    messages.value = []
    visibleError.value = ''
    visibleNotice.value = ''
    saveHistory()
    return true
  }

  function selectConversation(id: string) {
    if (isRunning.value || id === currentConversationId.value) return false
    persistCurrentConversation()
    const conversation = conversations.value.find((item) => item.id === id)
    if (!conversation) return false
    currentConversationId.value = conversation.id
    threadId.value = conversation.threadId
    messages.value = conversation.messages
    visibleError.value = ''
    visibleNotice.value = ''
    saveHistory()
    return true
  }

  function clearLocalHistory() {
    if (isRunning.value) return false
    conversations.value = []
    currentConversationId.value = undefined
    threadId.value = undefined
    messages.value = []
    visibleError.value = ''
    visibleNotice.value = ''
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
    currentConversationId,
    activeRunId,
    visibleError,
    visibleNotice,
    isRunning,
    isStopping,
    canStop,
    send,
    cancelActive,
    retry,
    newConversation,
    selectConversation,
    clearLocalHistory,
    canRetry,
    failureLabel,
  }
})
