import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import axe from 'axe-core'

import { settingsApi } from '@/api'
import type { Setting } from '@/types'
import ChatView from '@/views/ChatView.vue'

const TEST_RUN_ID = '00000000-0000-4000-8000-000000000012'

const setting = (id: number, key: string, value: string, encrypted = false): Setting => ({
  id,
  key,
  value,
  encrypted,
  updated_at: '2026-08-18T08:00:00Z',
})

async function mountChat() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/chat', name: 'Chat', component: ChatView },
      { path: '/settings', name: 'Settings', component: defineComponent({ template: '<p>设置页</p>' }) },
    ],
  })
  await router.push('/chat')
  await router.isReady()
  const host = defineComponent({
    components: { RouterView },
    template: '<main class="workspace-content"><router-view /></main>',
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return wrapper
}

function encodeSseEvent(id: number, type: string, payload: Record<string, unknown>) {
  return new TextEncoder().encode([
    `id: thread-basic:run-basic:${id}\n`,
    `event: ${type}\n`,
    `data: ${JSON.stringify({ thread_id: 'thread-basic', sequence: id, ...payload })}\n\n`,
  ].join(''))
}

function completedResponse(threadId = 'thread-basic') {
  const source = [
    `event: final_answer\n`,
    `data: ${JSON.stringify({ thread_id: threadId, run_id: TEST_RUN_ID, sequence: 1, text: '完成' })}\n\n`,
    `event: done\n`,
    `data: ${JSON.stringify({ thread_id: threadId, sequence: 2 })}\n\n`,
  ].join('')
  return streamResponse(source)
}

function streamResponse(source: string) {
  return {
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(source))
        controller.close()
      },
    }),
  } as Response
}

describe('基础流式对话路由流程', () => {
  beforeEach(() => {
    vi.spyOn(globalThis.crypto, 'randomUUID').mockReturnValue(TEST_RUN_ID)
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: {
        settings: [
          setting(1, 'chat_base_url', 'https://chat.example.test/v1'),
          setting(2, 'chat_model', 'chat-primary'),
          setting(3, 'chat_api_key', '***', true),
          setting(4, 'chat_timeout_seconds', '60'),
        ],
        total: 4,
      },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('发送消息、显示临时文本，并用安全 Markdown 的最终回答覆盖', async () => {
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    const responseStream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
    })
    const fetcher = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: responseStream,
    } as Response)
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('请概括素材')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    expect(fetcher).toHaveBeenCalledOnce()
    expect(wrapper.get('[data-testid="chat-send"]').attributes('disabled')).toBeDefined()
    streamController.enqueue(encodeSseEvent(1, 'text_delta', { delta: '正在整理临时内容' }))
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="assistant-message"]').text()).toContain('正在整理临时内容')
    })

    streamController.enqueue(encodeSseEvent(2, 'final_answer', {
      run_id: TEST_RUN_ID,
      text: '# 最终回答\n\n- [安全链接](https://example.com)\n- [危险链接](javascript:alert(1))\n\n<script>alert(1)</script>',
    }))
    streamController.enqueue(encodeSseEvent(3, 'done', {}))
    streamController.close()
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送')
    })

    const assistant = wrapper.get('[data-testid="assistant-message"]')
    expect(assistant.text()).not.toContain('正在整理临时内容')
    expect(assistant.get('h1').text()).toBe('最终回答')
    expect(assistant.find('script').exists()).toBe(false)
    expect(assistant.text()).toContain('<script>alert(1)</script>')
    const safeLink = assistant.get('a[href="https://example.com"]')
    expect(safeLink.attributes('rel')).toBe('noopener noreferrer')
    expect(safeLink.attributes('target')).toBe('_blank')
    expect(assistant.find('a[href^="javascript:"]').exists()).toBe(false)
  })

  it('首轮事件建立 thread_id，后续消息延续同一线程', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(completedResponse('thread-continued'))
      .mockResolvedValueOnce(completedResponse('thread-continued'))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('第一轮')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.findAll('[data-testid="assistant-message"]')).toHaveLength(1))
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    await input.setValue('第二轮')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))

    const secondRequest = fetcher.mock.calls[1]?.[1] as RequestInit
    expect(JSON.parse(String(secondRequest.body))).toEqual(expect.objectContaining({
      message: '第二轮',
      thread_id: 'thread-continued',
    }))
  })

  it('中文输入法组合期间 Enter 不发送，组合结束后可快捷发送', async () => {
    const fetcher = vi.fn().mockResolvedValue(completedResponse())
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('中文问题')
    await input.trigger('compositionstart')
    await input.trigger('keydown', { key: 'Enter' })
    expect(fetcher).not.toHaveBeenCalled()

    await input.trigger('compositionend')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledOnce())
  })

  it('配置缺失时不发请求并提供设置恢复入口', async () => {
    vi.mocked(settingsApi.list).mockResolvedValue({
      data: {
        settings: [
          setting(1, 'chat_base_url', ''),
          setting(2, 'chat_model', 'chat-primary'),
          setting(3, 'chat_api_key', '', true),
          setting(4, 'chat_timeout_seconds', '60'),
        ],
        total: 4,
      },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()

    expect(wrapper.get('[data-testid="chat-provider-missing"]').text()).toContain('服务地址')
    expect(wrapper.get('[data-testid="configure-chat-provider"]').attributes('href'))
      .toBe('/settings#chat-provider-settings')
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('连接中断时保留临时文本并明确标记回答不完整', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: text_delta\n',
      'data: {"thread_id":"thread-partial","sequence":1,"delta":"只收到这一段"}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('测试中断')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="assistant-message"]').text()).toContain('只收到这一段')
      expect(wrapper.get('[role="alert"]').text()).toContain('连接已中断')
    })
  })

  it('未知 SSE 事件显示协议错误', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: mystery_event\n',
      'data: {"thread_id":"thread-error","sequence":1}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('测试协议错误')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      expect(wrapper.get('[role="alert"]').text()).toContain('SSE 事件类型无法识别')
      expect(wrapper.get('[data-testid="assistant-message"]').text()).not.toContain('正在生成回答')
    })
  })

  it('空 final_answer 在 done 后显示明确的完成态', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: final_answer\n',
      `data: ${JSON.stringify({ thread_id: 'thread-empty', run_id: TEST_RUN_ID, sequence: 1, text: '' })}\n\n`,
      'event: done\n',
      'data: {"thread_id":"thread-empty","sequence":2}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('保持安静')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      const assistant = wrapper.get('[data-testid="assistant-message"]')
      expect(assistant.text()).toContain('本轮没有返回正文')
      expect(assistant.text()).not.toContain('正在生成回答')
    })
  })

  it('没有 final_answer 的正常 done 不会被标记为完整回答', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: text_delta\n',
      'data: {"thread_id":"thread-no-final","sequence":1,"delta":"临时正文"}\n\n',
      'event: done\n',
      'data: {"thread_id":"thread-no-final","sequence":2}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('测试缺失最终回答')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="assistant-message"]').text()).toContain('本轮回答未完整结束')
    })
  })

  it('空对话工作区没有明显可访问性违规', async () => {
    vi.stubGlobal('fetch', vi.fn())
    await mountChat()

    const result = await axe.run(document.body)
    expect(result.violations).toEqual([])
  })
})
