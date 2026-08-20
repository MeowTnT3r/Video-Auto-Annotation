import type {
  ChatDoneEvent,
  ChatRequest,
  ChatSseEvent,
  ChatStreamErrorCode,
} from '@/types'

export interface RawSseEvent {
  id?: string
  event: string
  data: string
}

export class ChatProtocolError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ChatProtocolError'
  }
}

export class ChatStreamInterruptedError extends Error {
  constructor() {
    super('连接已中断，已保留当前收到的回答。')
    this.name = 'ChatStreamInterruptedError'
  }
}

export class ChatRequestError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ChatRequestError'
  }
}

export interface ChatStreamResult {
  threadId: string
  reason: 'completed' | 'cancelled'
}

type ChatEventHandler = (event: ChatSseEvent) => void

const CHAT_ERROR_CODES = new Set<ChatStreamErrorCode>([
  'chat_model_unavailable',
  'tool_failure',
  'internal_stream_error',
])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function stringField(value: Record<string, unknown>, field: string): string {
  const candidate = value[field]
  if (typeof candidate !== 'string') {
    throw new ChatProtocolError(`SSE 事件缺少有效字段：${field}。`)
  }
  return candidate
}

function numberField(value: Record<string, unknown>, field: string): number {
  const candidate = value[field]
  if (typeof candidate !== 'number' || !Number.isFinite(candidate)) {
    throw new ChatProtocolError(`SSE 事件缺少有效字段：${field}。`)
  }
  return candidate
}

function recordField(value: Record<string, unknown>, field: string): Record<string, unknown> {
  const candidate = value[field]
  if (!isRecord(candidate)) {
    throw new ChatProtocolError(`SSE 事件缺少有效字段：${field}。`)
  }
  return candidate
}

function parseChatEvent(raw: RawSseEvent): ChatSseEvent {
  let payload: unknown
  try {
    payload = JSON.parse(raw.data) as unknown
  } catch {
    throw new ChatProtocolError('SSE 事件包含无效 JSON。')
  }
  if (!isRecord(payload)) throw new ChatProtocolError('SSE 事件数据必须是对象。')

  const envelope = {
    thread_id: stringField(payload, 'thread_id'),
    sequence: numberField(payload, 'sequence'),
  }
  switch (raw.event) {
    case 'text_delta':
      return { type: raw.event, ...envelope, delta: stringField(payload, 'delta') }
    case 'tool_call_start':
      return {
        type: raw.event,
        ...envelope,
        name: stringField(payload, 'name'),
        arguments: recordField(payload, 'arguments'),
      }
    case 'tool_call_result': {
      const completed = payload.completed_during_cancellation
      if (completed !== undefined && typeof completed !== 'boolean') {
        throw new ChatProtocolError('SSE 事件字段 completed_during_cancellation 无效。')
      }
      return {
        type: raw.event,
        ...envelope,
        name: stringField(payload, 'name'),
        result: recordField(payload, 'result'),
        ...(completed === undefined ? {} : { completed_during_cancellation: completed }),
      }
    }
    case 'error': {
      const code = stringField(payload, 'code')
      if (!CHAT_ERROR_CODES.has(code as ChatStreamErrorCode)) {
        throw new ChatProtocolError(`SSE 错误代码无法识别：${code}。`)
      }
      return {
        type: raw.event,
        ...envelope,
        code: code as ChatStreamErrorCode,
        message: stringField(payload, 'message'),
      }
    }
    case 'final_answer':
      return {
        type: raw.event,
        ...envelope,
        run_id: stringField(payload, 'run_id'),
        text: stringField(payload, 'text'),
      }
    case 'done': {
      const reason = payload.reason
      if (reason !== undefined && reason !== 'cancelled') {
        throw new ChatProtocolError('SSE done 事件包含无法识别的结束原因。')
      }
      return {
        type: raw.event,
        ...envelope,
        ...(reason === undefined ? {} : { reason }),
      }
    }
    default:
      throw new ChatProtocolError(`SSE 事件类型无法识别：${raw.event}。`)
  }
}

async function responseErrorMessage(response: Response): Promise<string> {
  try {
    const payload = await response.json() as unknown
    if (isRecord(payload) && typeof payload.detail === 'string') return payload.detail
  } catch {
    // The stable fallback below covers non-JSON proxy and server responses.
  }
  return `对话请求失败（${response.status}）。`
}

export async function streamChat(
  request: ChatRequest,
  onEvent: ChatEventHandler,
  fetcher: typeof fetch = fetch,
  lastEventId?: string,
): Promise<ChatStreamResult> {
  const response = await fetcher('/api/chat', {
    method: 'POST',
    headers: {
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
      ...(lastEventId ? { 'Last-Event-ID': lastEventId } : {}),
    },
    body: JSON.stringify(request),
  })
  if (!response.ok) throw new ChatRequestError(await responseErrorMessage(response))
  if (!response.body) throw new ChatRequestError('对话服务没有返回可读取的数据流。')

  const delivered = new Set<string>()
  let threadId = request.thread_id
  for await (const rawEvent of parseSseEvents(response.body)) {
    const event = parseChatEvent(rawEvent)
    if (event.type === 'final_answer' && event.run_id !== request.run_id) {
      throw new ChatProtocolError('final_answer 不属于当前对话运行。')
    }
    const identity = rawEvent.id ?? `${event.thread_id}:${request.run_id}:${event.sequence}`
    if (delivered.has(identity)) continue
    delivered.add(identity)

    if (threadId !== undefined && event.thread_id !== threadId) {
      throw new ChatProtocolError('同一轮对话返回了不一致的 thread_id。')
    }
    threadId = event.thread_id
    onEvent(event)
    if (event.type === 'done') {
      return {
        threadId,
        reason: (event as ChatDoneEvent).reason === 'cancelled' ? 'cancelled' : 'completed',
      }
    }
  }
  throw new ChatStreamInterruptedError()
}

export async function* parseSseEvents(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<RawSseEvent> {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let eventId: string | undefined
  let eventName = ''
  let dataLines: string[] = []
  let skipLeadingLf = false

  function appendDecoded(text: string) {
    if (!text) return
    const nextText = skipLeadingLf && text.startsWith('\n') ? text.slice(1) : text
    skipLeadingLf = false
    buffer += nextText
  }

  function takeLine(): string | undefined {
    for (let index = 0; index < buffer.length; index += 1) {
      const character = buffer[index]
      if (character === '\n') {
        const line = buffer.slice(0, index)
        buffer = buffer.slice(index + 1)
        return line
      }
      if (character === '\r') {
        const hasNextCharacter = index + 1 < buffer.length
        const delimiterLength = hasNextCharacter && buffer[index + 1] === '\n' ? 2 : 1
        skipLeadingLf = !hasNextCharacter
        const line = buffer.slice(0, index)
        buffer = buffer.slice(index + delimiterLength)
        return line
      }
    }
    return undefined
  }

  function dispatch(): RawSseEvent | undefined {
    if (dataLines.length === 0) {
      eventName = ''
      eventId = undefined
      return undefined
    }
    const event = {
      id: eventId,
      event: eventName || 'message',
      data: dataLines.join('\n'),
    }
    eventName = ''
    eventId = undefined
    dataLines = []
    return event
  }

  function consumeLine(line: string): RawSseEvent | undefined {
    if (line === '') return dispatch()
    if (line.startsWith(':')) return undefined

    const separator = line.indexOf(':')
    const field = separator === -1 ? line : line.slice(0, separator)
    let value = separator === -1 ? '' : line.slice(separator + 1)
    if (value.startsWith(' ')) value = value.slice(1)

    if (field === 'event') eventName = value
    if (field === 'data') dataLines.push(value)
    if (field === 'id' && !value.includes('\0')) eventId = value
    return undefined
  }

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      appendDecoded(decoder.decode(value, { stream: true }))
      let line = takeLine()
      while (line !== undefined) {
        const event = consumeLine(line)
        if (event) yield event
        line = takeLine()
      }
    }
    appendDecoded(decoder.decode())
    let finalLine = takeLine()
    while (finalLine !== undefined) {
      const event = consumeLine(finalLine)
      if (event) yield event
      finalLine = takeLine()
    }
  } finally {
    reader.releaseLock()
  }
}
