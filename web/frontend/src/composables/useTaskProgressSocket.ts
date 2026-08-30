import { computed, onUnmounted, ref, toValue, type MaybeRefOrGetter } from 'vue'

import type { TaskStatus, WsProgressData } from '@/types'

export type TaskProgressConnectionState =
  | 'idle'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'disconnected'

const MAX_RECONNECT_ATTEMPTS = 10
const PING_INTERVAL_MS = 30_000
const TASK_STATUSES = new Set<TaskStatus>(['pending', 'processing', 'completed', 'partial', 'failed', 'cancelled'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function parseTaskProgressData(value: unknown): WsProgressData | null {
  if (!isRecord(value) || !Number.isInteger(value.task_id) || Number(value.task_id) <= 0) return null

  const stringFields = ['type', 'event', 'from_provider', 'to_provider', 'message', 'error'] as const
  if (stringFields.some((field) => value[field] !== undefined && typeof value[field] !== 'string')) return null
  if (value.current_video !== undefined && value.current_video !== null && typeof value.current_video !== 'string') return null

  const countFields = ['processed_videos', 'total_videos', 'successful_videos', 'failed_videos'] as const
  if (countFields.some((field) => value[field] !== undefined
    && (!Number.isInteger(value[field]) || Number(value[field]) < 0))) return null
  if (value.progress !== undefined && (typeof value.progress !== 'number' || !Number.isFinite(value.progress))) return null
  if (value.status !== undefined && (typeof value.status !== 'string' || !TASK_STATUSES.has(value.status as TaskStatus))) return null
  if (value.result !== undefined && !isRecord(value.result)) return null

  return value as unknown as WsProgressData
}

export function useTaskProgressSocket(taskId: MaybeRefOrGetter<number>) {
  const connectionState = ref<TaskProgressConnectionState>('idle')
  const lastData = ref<WsProgressData | null>(null)
  const reconnectAttempt = ref(0)
  const hasReconnected = ref(false)
  const connected = computed(() => connectionState.value === 'connected')
  let socket: WebSocket | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | undefined
  let pingTimer: ReturnType<typeof setInterval> | undefined
  let intentionallyStopped = false
  let disposed = false
  let connectedBefore = false

  function clearTimers() {
    if (reconnectTimer !== undefined) clearTimeout(reconnectTimer)
    if (pingTimer !== undefined) clearInterval(pingTimer)
    reconnectTimer = undefined
    pingTimer = undefined
  }

  function startPing(activeSocket: WebSocket) {
    if (pingTimer !== undefined) clearInterval(pingTimer)
    pingTimer = setInterval(() => {
      if (activeSocket === socket && activeSocket.readyState === WebSocket.OPEN) activeSocket.send('ping')
    }, PING_INTERVAL_MS)
  }

  function reconnectDelay(attempt: number) {
    return Math.min(1_000 * 2 ** (attempt - 1), 15_000)
  }

  function scheduleReconnect() {
    if (disposed || intentionallyStopped) return
    if (reconnectAttempt.value >= MAX_RECONNECT_ATTEMPTS) {
      connectionState.value = 'disconnected'
      return
    }
    reconnectAttempt.value += 1
    connectionState.value = 'reconnecting'
    reconnectTimer = setTimeout(() => openSocket(true), reconnectDelay(reconnectAttempt.value))
  }

  function openSocket(isReconnect: boolean) {
    if (disposed || intentionallyStopped) return
    if (socket && (socket.readyState === WebSocket.CONNECTING || socket.readyState === WebSocket.OPEN)) return

    connectionState.value = isReconnect ? 'reconnecting' : 'connecting'
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const activeSocket = new WebSocket(`${protocol}//${location.host}/api/ws/progress/${toValue(taskId)}`)
    socket = activeSocket

    activeSocket.onopen = () => {
      if (activeSocket !== socket) return
      hasReconnected.value = connectedBefore
      connectedBefore = true
      reconnectAttempt.value = 0
      connectionState.value = 'connected'
      startPing(activeSocket)
    }

    activeSocket.onmessage = (event) => {
      if (activeSocket !== socket || event.data === 'pong') return
      try {
        const parsed = parseTaskProgressData(JSON.parse(event.data) as unknown)
        if (parsed) lastData.value = parsed
      } catch {
        // Malformed traffic does not erase the last valid progress state.
      }
    }

    activeSocket.onerror = () => {
      if (activeSocket === socket) activeSocket.close()
    }

    activeSocket.onclose = () => {
      if (activeSocket !== socket) return
      socket = null
      if (pingTimer !== undefined) clearInterval(pingTimer)
      pingTimer = undefined
      if (disposed || intentionallyStopped) {
        connectionState.value = 'idle'
        return
      }
      scheduleReconnect()
    }
  }

  function connect() {
    if (disposed) return
    intentionallyStopped = false
    if (connectionState.value === 'disconnected') reconnectAttempt.value = 0
    openSocket(connectedBefore)
  }

  function disconnect() {
    intentionallyStopped = true
    clearTimers()
    const activeSocket = socket
    socket = null
    connectionState.value = 'idle'
    reconnectAttempt.value = 0
    hasReconnected.value = false
    connectedBefore = false
    activeSocket?.close()
  }

  function stop() {
    disconnect()
  }

  onUnmounted(() => {
    disposed = true
    disconnect()
  })

  return {
    connected,
    connectionState,
    reconnectAttempt,
    hasReconnected,
    lastData,
    connect,
    disconnect,
    stop,
  }
}
