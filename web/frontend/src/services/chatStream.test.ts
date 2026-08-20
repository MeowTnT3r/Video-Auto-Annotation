import { describe, expect, it, vi } from 'vitest'

import { parseSseEvents, streamChat } from '@/services/chatStream'

function byteStream(bytes: Uint8Array, cuts: number[]): ReadableStream<Uint8Array> {
  const chunks: Uint8Array[] = []
  let offset = 0
  for (const cut of cuts) {
    chunks.push(bytes.slice(offset, cut))
    offset = cut
  }
  chunks.push(bytes.slice(offset))

  return new ReadableStream({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(chunk))
      controller.close()
    },
  })
}

describe('SSE 协议解析器', () => {
  it('跨任意字节块解析字段、多行 data 与 UTF-8 中文', async () => {
    const source = [
      'id: thread-1:run-1:1\r\n',
      'event: text_delta\r\n',
      'data: {"thread_id":"thread-1",\r\n',
      'data: "sequence":1,"delta":"你好"}\r\n',
      '\r\n',
    ].join('')
    const bytes = new TextEncoder().encode(source)
    const chineseStart = source.indexOf('你')
    const prefixBytes = new TextEncoder().encode(source.slice(0, chineseStart)).length
    const events = []

    for await (const event of parseSseEvents(byteStream(bytes, [1, 7, 31, prefixBytes + 1]))) {
      events.push(event)
    }

    expect(events).toEqual([
      {
        id: 'thread-1:run-1:1',
        event: 'text_delta',
        data: '{"thread_id":"thread-1",\n"sequence":1,"delta":"你好"}',
      },
    ])
  })

  it('只把当前事件显式提供的 id 用于去重身份', async () => {
    const source = [
      'id: event-1\n',
      'event: text_delta\n',
      'data: first\n\n',
      'event: text_delta\n',
      'data: second\n\n',
    ].join('')
    const events = []

    for await (const event of parseSseEvents(byteStream(new TextEncoder().encode(source), []))) {
      events.push(event)
    }

    expect(events).toEqual([
      { id: 'event-1', event: 'text_delta', data: 'first' },
      { id: undefined, event: 'text_delta', data: 'second' },
    ])
  })

  it('接受 SSE 标准允许的纯 CR 行尾', async () => {
    const source = [
      'id: event-cr\r',
      'event: text_delta\r',
      'data: pure-cr\r',
      '\r',
    ].join('')
    const events = []

    for await (const event of parseSseEvents(byteStream(new TextEncoder().encode(source), [4, 17]))) {
      events.push(event)
    }

    expect(events).toEqual([
      { id: 'event-cr', event: 'text_delta', data: 'pure-cr' },
    ])
  })

  it('CRLF 恰好跨网络块时不会产生额外空行', async () => {
    const source = 'id: event-split\r\nevent: text_delta\r\ndata: split-crlf\r\n\r\n'
    const firstCarriageReturn = source.indexOf('\r') + 1
    const events = []

    for await (const event of parseSseEvents(byteStream(
      new TextEncoder().encode(source),
      [firstCarriageReturn],
    ))) {
      events.push(event)
    }

    expect(events).toEqual([
      { id: 'event-split', event: 'text_delta', data: 'split-crlf' },
    ])
  })

  it('发送 POST 请求并按事件 id 去重后交付已验证事件', async () => {
    const source = [
      'id: thread-1:run-1:1\n',
      'event: text_delta\n',
      'data: {"thread_id":"thread-1","sequence":1,"delta":"临时"}\n\n',
      'id: thread-1:run-1:1\n',
      'event: text_delta\n',
      'data: {"thread_id":"thread-1","sequence":1,"delta":"临时"}\n\n',
      'id: thread-1:run-1:2\n',
      'event: final_answer\n',
      'data: {"thread_id":"thread-1","run_id":"run-1","sequence":2,"text":"权威回答"}\n\n',
      'id: thread-1:run-1:3\n',
      'event: done\n',
      'data: {"thread_id":"thread-1","sequence":3}\n\n',
    ].join('')
    const fetcher = vi.fn().mockResolvedValue(new Response(byteStream(new TextEncoder().encode(source), []), {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream' },
    }))
    const events: string[] = []

    const result = await streamChat(
      { message: '请回答', run_id: 'run-1' },
      (event) => events.push(event.type === 'text_delta' ? event.delta : event.type),
      fetcher,
    )

    expect(fetcher).toHaveBeenCalledWith('/api/chat', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ message: '请回答', run_id: 'run-1' }),
    }))
    expect(events).toEqual(['临时', 'final_answer', 'done'])
    expect(result).toEqual({ threadId: 'thread-1', reason: 'completed' })
  })

  it('恢复请求发送 Last-Event-ID 而不改变请求正文', async () => {
    const source = [
      'id: thread-1:run-1:2\n',
      'event: done\n',
      'data: {"thread_id":"thread-1","sequence":2}\n\n',
    ].join('')
    const fetcher = vi.fn().mockResolvedValue(new Response(
      byteStream(new TextEncoder().encode(source), []),
      { status: 200 },
    ))

    await streamChat(
      { message: '恢复', run_id: 'run-1', thread_id: 'thread-1' },
      () => undefined,
      fetcher,
      'thread-1:run-1:1',
    )

    expect(fetcher).toHaveBeenCalledWith('/api/chat', expect.objectContaining({
      headers: expect.objectContaining({ 'Last-Event-ID': 'thread-1:run-1:1' }),
      body: JSON.stringify({ message: '恢复', run_id: 'run-1', thread_id: 'thread-1' }),
    }))
  })

  it('未知事件进入协议错误而不是被静默忽略', async () => {
    const source = [
      'event: mystery_event\n',
      'data: {"thread_id":"thread-1","sequence":1}\n\n',
    ].join('')
    const fetcher = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: byteStream(new TextEncoder().encode(source), []),
    } as Response)

    await expect(streamChat(
      { message: '测试未知事件', run_id: 'run-1' },
      () => undefined,
      fetcher,
    )).rejects.toThrow('SSE 事件类型无法识别：mystery_event。')
  })

  it('连接在 done 前结束时报告中断并保留已交付事件', async () => {
    const source = [
      'event: text_delta\n',
      'data: {"thread_id":"thread-1","sequence":1,"delta":"已收到部分"}\n\n',
    ].join('')
    const fetcher = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: byteStream(new TextEncoder().encode(source), []),
    } as Response)
    const deltas: string[] = []

    await expect(streamChat(
      { message: '测试连接中断', run_id: 'run-1' },
      (event) => {
        if (event.type === 'text_delta') deltas.push(event.delta)
      },
      fetcher,
    )).rejects.toThrow('连接已中断，已保留当前收到的回答。')
    expect(deltas).toEqual(['已收到部分'])
  })

  it('final_answer 属于其他 run_id 时进入协议错误', async () => {
    const source = [
      'event: final_answer\n',
      'data: {"thread_id":"thread-1","run_id":"run-other","sequence":1,"text":"错误轮次"}\n\n',
      'event: done\n',
      'data: {"thread_id":"thread-1","sequence":2}\n\n',
    ].join('')
    const fetcher = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: byteStream(new TextEncoder().encode(source), []),
    } as Response)

    await expect(streamChat(
      { message: '验证运行身份', run_id: 'run-current' },
      () => undefined,
      fetcher,
    )).rejects.toThrow('final_answer 不属于当前对话运行。')
  })
})
