import { computed, onUnmounted, ref } from 'vue'

import type { WsProgressData } from '@/types'

export type TaskProgressConnectionState =
  | 'idle'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'disconnected'

const MAX_RECONNECT_ATTEMPTS = 10
const PING_INTERVAL_MS = 30_000

export function useWebSocket(taskId: number) {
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
    const activeSocket = new WebSocket(`${protocol}//${location.host}/api/ws/progress/${taskId}`)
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
        lastData.value = JSON.parse(event.data) as WsProgressData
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
