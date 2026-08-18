import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { streamChat } from '@/services/chatStream'
import type { ChatSseEvent } from '@/types'

export type ChatMessageStatus = 'complete' | 'streaming' | 'incomplete'

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  status: ChatMessageStatus
  runId: string
  error?: string
}

export const useChatStore = defineStore('chat', () => {
  const threadId = ref<string>()
  const messages = ref<ChatMessage[]>([])
  const activeRunId = ref<string>()
  const visibleError = ref('')
  const isRunning = computed(() => activeRunId.value !== undefined)

  function applyEvent(message: ChatMessage, event: ChatSseEvent) {
    threadId.value = event.thread_id
    if (event.type === 'text_delta') message.text += event.delta
    if (event.type === 'final_answer') message.text = event.text
    if (event.type === 'error') {
      message.error = event.message
      visibleError.value = event.message
    }
  }

  async function send(source: string) {
    const text = source.trim()
    if (!text || isRunning.value) return false

    const runId = crypto.randomUUID()
    const userMessage: ChatMessage = {
      id: `${runId}:user`,
      role: 'user',
      text,
      status: 'complete',
      runId,
    }
    const assistantMessage: ChatMessage = {
      id: `${runId}:assistant`,
      role: 'assistant',
      text: '',
      status: 'streaming',
      runId,
    }
    messages.value.push(userMessage, assistantMessage)
    const currentAssistantMessage = messages.value[messages.value.length - 1]
    if (!currentAssistantMessage) return false
    let receivedFinalAnswer = false
    activeRunId.value = runId
    visibleError.value = ''

    try {
      const result = await streamChat(
        {
          message: text,
          run_id: runId,
          ...(threadId.value ? { thread_id: threadId.value } : {}),
        },
        (event) => {
          if (event.type === 'final_answer') receivedFinalAnswer = true
          applyEvent(currentAssistantMessage, event)
        },
      )
      threadId.value = result.threadId
      currentAssistantMessage.status = currentAssistantMessage.error
        || result.reason === 'cancelled'
        || !receivedFinalAnswer
        ? 'incomplete'
        : 'complete'
    } catch (error) {
      currentAssistantMessage.status = 'incomplete'
      currentAssistantMessage.error = error instanceof Error ? error.message : '对话连接发生未知错误。'
      visibleError.value = currentAssistantMessage.error
    } finally {
      activeRunId.value = undefined
    }
    return true
  }

  return {
    threadId,
    messages,
    activeRunId,
    visibleError,
    isRunning,
    send,
  }
})
