import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { chatApi, settingsApi, tasksApi } from '@/api'
import { accessibilityViolationIds } from '@/test/accessibility'
import {
  CHAT_HISTORY_LIMITS,
  CHAT_HISTORY_STORAGE_KEY,
  CHAT_HISTORY_VERSION,
} from '@/services/chatHistory'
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
    `id: ${TEST_RUN_ID}:${TEST_RUN_ID}:${id}\n`,
    `event: ${type}\n`,
    `data: ${JSON.stringify({ thread_id: TEST_RUN_ID, sequence: id, ...payload })}\n\n`,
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
  const normalizedSource = source.replace(
    /"thread_id":"[^"]+"/g,
    `"thread_id":"${TEST_RUN_ID}"`,
  )
  return {
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(normalizedSource))
        controller.close()
      },
    }),
  } as Response
}

function quotaBlockedStorage(): Storage {
  const backing = new Map<string, string>()
  return {
    get length() { return backing.size },
    key: (index: number) => [...backing.keys()][index] ?? null,
    getItem: (key: string) => backing.get(key) ?? null,
    setItem: () => {
      throw new DOMException('配额已满', 'QuotaExceededError')
    },
    removeItem: (key: string) => {
      backing.delete(key)
    },
    clear: () => backing.clear(),
  }
}

describe('基础流式对话路由流程', () => {
  beforeEach(() => {
    localStorage.clear()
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
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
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
      thread_id: TEST_RUN_ID,
    }))
  })

  it('新建对话清空当前上下文并让下一轮使用新的线程标识', async () => {
    const nextRunId = '00000000-0000-4000-8000-000000000014'
    vi.mocked(globalThis.crypto.randomUUID)
      .mockReturnValueOnce(TEST_RUN_ID)
      .mockReturnValueOnce(nextRunId)
    const fetcher = vi.fn()
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
      .mockResolvedValueOnce(completedResponse(nextRunId))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('第一个主题')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    await wrapper.get('[data-testid="chat-new"]').trigger('click')
    expect(wrapper.findAll('[data-testid="user-message"]')).toHaveLength(0)
    expect(wrapper.text()).toContain('开始一轮对话')

    await input.setValue('第二个主题')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))

    const secondRequest = JSON.parse(String((fetcher.mock.calls[1]?.[1] as RequestInit).body))
    expect(secondRequest).toEqual(expect.objectContaining({
      message: '第二个主题',
      thread_id: nextRunId,
      run_id: nextRunId,
    }))
  })

  it('刷新后恢复当前 transcript 并继续使用原线程', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
    vi.stubGlobal('fetch', fetcher)
    const firstMount = await mountChat()
    const firstInput = firstMount.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await firstInput.setValue('记住这个上下文')
    await firstInput.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(firstMount.get('[data-testid="chat-send"]').text()).toBe('发送'))
    firstMount.unmount()

    const restoredMount = await mountChat()
    expect(restoredMount.get('[data-testid="user-message"]').text()).toContain('记住这个上下文')
    expect(restoredMount.get('[data-testid="assistant-message"]').text()).toContain('完成')
    expect(restoredMount.get('[data-testid="chat-history-item"]').text()).toContain('记住这个上下文')

    const restoredInput = restoredMount.get('textarea[aria-label="发送给对话 Agent 的消息"]')
    await restoredInput.setValue('继续刚才的话题')
    await restoredInput.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))

    const continuedRequest = JSON.parse(String((fetcher.mock.calls[1]?.[1] as RequestInit).body))
    expect(continuedRequest).toEqual(expect.objectContaining({
      message: '继续刚才的话题',
      thread_id: TEST_RUN_ID,
    }))
  })

  it('刷新时把活跃轮次标记为连接中断并用原 run_id 重放', async () => {
    let abandonedController!: ReadableStreamDefaultController<Uint8Array>
    const fetcher = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: new ReadableStream<Uint8Array>({
          start(controller) {
            abandonedController = controller
          },
        }),
      } as Response)
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
    vi.stubGlobal('fetch', fetcher)
    const firstMount = await mountChat()
    const input = firstMount.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('恢复未完成回答')
    await input.trigger('keydown', { key: 'Enter' })
    abandonedController.enqueue(encodeSseEvent(1, 'text_delta', { delta: '刷新前已收到的文本' }))
    await vi.waitFor(() => expect(firstMount.get('[data-testid="assistant-message"]').text())
      .toContain('刷新前已收到的文本'))
    firstMount.unmount()

    const restoredMount = await mountChat()
    const restoredAssistant = restoredMount.get('[data-testid="assistant-message"]')
    expect(restoredAssistant.text()).toContain('刷新前已收到的文本')
    expect(restoredAssistant.text()).toContain('原回答连接已中断')
    expect(restoredAssistant.get('[data-testid="chat-error-kind"]').text()).toBe('网络连接失败')

    await restoredAssistant.get('[data-testid="chat-retry"]').trigger('click')
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
    const replayRequest = JSON.parse(String((fetcher.mock.calls[1]?.[1] as RequestInit).body))
    expect(replayRequest).toEqual({
      message: '恢复未完成回答',
      run_id: TEST_RUN_ID,
      thread_id: TEST_RUN_ID,
    })
    expect((fetcher.mock.calls[1]?.[1] as RequestInit).headers).toMatchObject({
      'Last-Event-ID': `${TEST_RUN_ID}:${TEST_RUN_ID}:0`,
    })
    abandonedController.close()
  })

  it('中断轮次再次重放失败时仍保留刷新前的已知文本', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'replay-thread',
      conversations: [{
        id: 'replay-thread',
        title: '重放保护',
        updatedAt: '2026-08-18T08:00:00.000Z',
        threadId: 'replay-thread',
        messages: [
          {
            id: 'replay-run:user',
            role: 'user',
            text: '继续未完成回答',
            status: 'complete',
            runId: 'replay-run',
          },
          {
            id: 'replay-run:assistant',
            role: 'assistant',
            text: '刷新前保留的正文',
            status: 'streaming',
            runId: 'replay-run',
            threadId: 'replay-thread',
            requestText: '继续未完成回答',
          },
        ],
      }],
    }))
    const fetcher = vi.fn().mockRejectedValue(new TypeError('Failed to fetch again'))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()

    await wrapper.get('[data-testid="chat-retry"]').trigger('click')
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-error-kind"]').text())
      .toBe('网络连接失败'))

    expect(wrapper.get('[data-testid="assistant-message"]').text()).toContain('刷新前保留的正文')
    const retryRequest = JSON.parse(String((fetcher.mock.calls[0]?.[1] as RequestInit).body))
    expect(retryRequest).toEqual({
      message: '继续未完成回答',
      run_id: 'replay-run',
      thread_id: 'replay-thread',
    })
    expect((fetcher.mock.calls[0]?.[1] as RequestInit).headers).toMatchObject({
      'Last-Event-ID': 'replay-thread:replay-run:0',
    })
  })

  it('可以在近期对话之间切换并清除全部本地历史', async () => {
    const secondRunId = '00000000-0000-4000-8000-000000000024'
    vi.mocked(globalThis.crypto.randomUUID)
      .mockReturnValueOnce(TEST_RUN_ID)
      .mockReturnValueOnce(secondRunId)
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
      .mockResolvedValueOnce(completedResponse(secondRunId)))
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('历史主题甲')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))
    await wrapper.get('[data-testid="chat-new"]').trigger('click')
    await input.setValue('历史主题乙')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const historyItems = wrapper.findAll('[data-testid="chat-history-item"]')
    expect(historyItems).toHaveLength(2)
    const firstConversation = historyItems.find((item) => item.text().includes('历史主题甲'))
    expect(firstConversation).toBeDefined()
    await firstConversation!.trigger('click')
    expect(wrapper.get('[data-testid="user-message"]').text()).toContain('历史主题甲')
    expect(wrapper.get('[data-testid="user-message"]').text()).not.toContain('历史主题乙')

    await wrapper.get('[data-testid="chat-clear-history"]').trigger('click')
    expect(wrapper.findAll('[data-testid="chat-history-item"]')).toHaveLength(0)
    expect(wrapper.findAll('[data-testid="user-message"]')).toHaveLength(0)
    expect(localStorage.getItem(CHAT_HISTORY_STORAGE_KEY)).toBeNull()
  })

  it('选择历史对话不改变排序，发送新一轮后才将当前对话置顶', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'conversation-newer',
      conversations: [
        {
          id: 'conversation-newer',
          title: '较新的对话',
          updatedAt: '2026-08-18T09:00:00.000Z',
          threadId: 'conversation-newer',
          messages: [{
            id: 'newer:user', role: 'user', text: '较新的对话', status: 'complete', runId: 'newer',
          }],
        },
        {
          id: 'conversation-older',
          title: '较早的对话',
          updatedAt: '2026-08-18T08:00:00.000Z',
          threadId: 'conversation-older',
          messages: [{
            id: 'older:user', role: 'user', text: '较早的对话', status: 'complete', runId: 'older',
          }],
        },
      ],
    }))
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(completedResponse('conversation-older')))
    const wrapper = await mountChat()

    const older = wrapper.findAll('[data-testid="chat-history-item"]')
      .find((item) => item.text().includes('较早的对话'))
    await older!.trigger('click')

    expect(wrapper.findAll('[data-testid="chat-history-item"]')[0]?.text()).toContain('较新的对话')
    expect(wrapper.get('[data-testid="chat-history-item"][aria-current="true"]').text())
      .toContain('较早的对话')

    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')
    await input.setValue('开始新一轮')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    expect(wrapper.findAll('[data-testid="chat-history-item"]')[0]?.text()).toContain('较早的对话')
  })

  it('允许通过拖拽手动调整同一区域内的对话顺序', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      conversations: ['甲', '乙', '丙'].map((title, index) => ({
        id: `manual-${index}`,
        title: `对话${title}`,
        updatedAt: `2026-08-18T0${9 - index}:00:00.000Z`,
        threadId: `manual-${index}`,
        messages: [{
          id: `manual-${index}:user`, role: 'user', text: `对话${title}`, status: 'complete', runId: `manual-${index}`,
        }],
      })),
    }))
    vi.stubGlobal('fetch', vi.fn())
    const wrapper = await mountChat()
    const items = wrapper.findAll('[data-testid="chat-history-item"]')

    await items[2]!.trigger('dragstart', { dataTransfer: new DataTransfer() })
    await items[0]!.trigger('drop', { dataTransfer: new DataTransfer() })

    expect(wrapper.findAll('[data-testid="chat-history-item"]').map((item) => item.text()))
      .toEqual(['对话丙', '对话甲', '对话乙'])
  })

  it('回答在后台生成时仍可新建、查看并继续其他对话', async () => {
    vi.mocked(globalThis.crypto.randomUUID)
      .mockReturnValueOnce(TEST_RUN_ID)
      .mockReturnValueOnce('00000000-0000-4000-8000-000000000099')
    let firstController!: ReadableStreamDefaultController<Uint8Array>
    const fetcher = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: new ReadableStream<Uint8Array>({
          start(controller) { firstController = controller },
        }),
      } as Response)
      .mockResolvedValueOnce(completedResponse('background-second'))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('后台运行的主题')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledOnce())

    expect(wrapper.get('[data-testid="chat-new"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="chat-new"]').trigger('click')
    expect(wrapper.text()).toContain('开始一轮对话')

    await input.setValue('并行的新主题')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))

    const backgroundConversation = wrapper.findAll('[data-testid="chat-history-item"]')
      .find((item) => item.text().includes('后台运行的主题'))
    expect(backgroundConversation?.attributes('data-running')).toBe('true')
    await backgroundConversation!.trigger('click')
    expect(wrapper.get('[data-testid="user-message"]').text()).toContain('后台运行的主题')

    firstController.enqueue(encodeSseEvent(1, 'final_answer', {
      run_id: TEST_RUN_ID,
      text: '后台回答完成',
    }))
    firstController.enqueue(encodeSseEvent(2, 'done', {}))
    firstController.close()
    await vi.waitFor(() => expect(wrapper.get('[data-testid="assistant-message"]').text())
      .toContain('后台回答完成'))
  })

  it('可以只删除一个对话而不影响其他历史', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'keep-thread',
      conversations: [
        {
          id: 'keep-thread', title: '保留对话', updatedAt: '2026-08-18T09:00:00.000Z',
          threadId: 'keep-thread', messages: [{
            id: 'keep:user', role: 'user', text: '保留对话', status: 'complete', runId: 'keep',
          }],
        },
        {
          id: 'delete-thread', title: '删除对话', updatedAt: '2026-08-18T08:00:00.000Z',
          threadId: 'delete-thread', messages: [{
            id: 'delete:user', role: 'user', text: '删除对话', status: 'complete', runId: 'delete',
          }],
        },
      ],
    }))
    vi.stubGlobal('fetch', vi.fn())
    const wrapper = await mountChat()

    const deleteButton = wrapper.findAll('[data-testid="chat-delete-conversation"]')
      .find((item) => item.attributes('aria-label')?.includes('：删除对话'))
    await deleteButton!.trigger('click')

    expect(wrapper.text()).toContain('删除对话')
    expect(wrapper.get('[data-testid="chat-delete-confirm"]').text()).toContain('确认')
    await wrapper.get('[data-testid="chat-delete-confirm"]').trigger('click')

    expect(wrapper.text()).not.toContain('删除对话')
    expect(wrapper.text()).toContain('保留对话')
    expect(wrapper.get('[data-testid="user-message"]').text()).toContain('保留对话')
  })

  it('可新建项目文件夹并把历史对话拖入文件夹', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'movable-thread',
      conversations: [{
        id: 'movable-thread', title: '待整理对话', updatedAt: '2026-08-18T09:00:00.000Z',
        threadId: 'movable-thread', messages: [{
          id: 'movable:user', role: 'user', text: '待整理对话', status: 'complete', runId: 'movable',
        }],
      }],
    }))
    vi.stubGlobal('fetch', vi.fn())
    const wrapper = await mountChat()

    await wrapper.get('[data-testid="chat-new-folder"]').trigger('click')
    await wrapper.get('[data-testid="chat-folder-name"]').setValue('剪辑项目')
    await wrapper.get('[data-testid="chat-create-folder"]').trigger('click')

    const conversation = wrapper.get('[data-testid="chat-history-item"]')
    expect(conversation.attributes('draggable')).toBe('true')
    await conversation.trigger('dragstart', { dataTransfer: new DataTransfer() })
    await wrapper.get('[data-testid="chat-folder"]').trigger('drop', { dataTransfer: new DataTransfer() })

    expect(wrapper.get('[data-testid="chat-folder"]').text()).toContain('剪辑项目')
    expect(wrapper.get('[data-testid="chat-folder"]').text()).toContain('待整理对话')
  })

  it('删除文件夹时保留其中的对话并移回未归档区', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'folder-thread',
      folders: [{ id: 'project-folder', name: '待删除项目', createdAt: '2026-08-18T08:00:00.000Z' }],
      conversations: [{
        id: 'folder-thread',
        title: '文件夹内对话',
        updatedAt: '2026-08-18T09:00:00.000Z',
        threadId: 'folder-thread',
        folderId: 'project-folder',
        messages: [{
          id: 'folder:user', role: 'user', text: '文件夹内对话', status: 'complete', runId: 'folder',
        }],
      }],
    }))
    vi.stubGlobal('fetch', vi.fn())
    const wrapper = await mountChat()

    expect(wrapper.get('[data-testid="chat-current-folder"]').text()).toContain('待删除项目')

    await wrapper.get('[data-testid="chat-delete-folder"]').trigger('click')

    expect(wrapper.find('[data-testid="chat-folder"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="chat-unfiled-conversations"]').text())
      .toContain('文件夹内对话')
    const stored = JSON.parse(localStorage.getItem(CHAT_HISTORY_STORAGE_KEY) ?? '{}')
    expect(stored.folders).toEqual([])
    expect(stored.conversations[0]).not.toHaveProperty('folderId')
  })

  it('可以从指定文件夹直接新建对话并持久化归属', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      folders: [{ id: 'direct-folder', name: '纪录片项目', createdAt: '2026-08-18T08:00:00.000Z' }],
      conversations: [],
    }))
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(completedResponse(TEST_RUN_ID)))
    const wrapper = await mountChat()

    await wrapper.get('[data-testid="chat-new-conversation-in-folder"]').trigger('click')
    expect(wrapper.get('[data-testid="chat-empty-heading"]').text()).toContain('纪录片项目')
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')
    await input.setValue('文件夹中的新主题')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    expect(wrapper.get('[data-testid="chat-folder"]').text()).toContain('文件夹中的新主题')
    const stored = JSON.parse(localStorage.getItem(CHAT_HISTORY_STORAGE_KEY) ?? '{}')
    expect(stored.conversations[0]).toEqual(expect.objectContaining({ folderId: 'direct-folder' }))
  })

  it('保留全部对话历史，仅裁剪单个对话的最旧消息', async () => {
    const messages = Array.from({ length: CHAT_HISTORY_LIMITS.messagesPerConversation + 2 }, (_, index) => ({
      id: `bounded-${index}`,
      role: 'user',
      text: index === 0 ? 'DROP-OLDEST' : `保留消息 ${index}`,
      status: 'complete',
      runId: `run-${index}`,
    }))
    const conversations = Array.from({ length: 30 }, (_, index) => ({
      id: `conversation-${index}`,
      title: `容量会话 ${index}`,
      updatedAt: `2026-08-${String(index + 1).padStart(2, '0')}T08:00:00.000Z`,
      threadId: `thread-${index}`,
      messages: index === 29
        ? messages
        : [{
            id: `message-${index}`,
            role: 'user',
            text: `会话正文 ${index}`,
            status: 'complete',
            runId: `run-${index}`,
          }],
    }))
    const currentConversationId = 'conversation-29'
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId,
      conversations,
    }))
    vi.stubGlobal('fetch', vi.fn())

    const wrapper = await mountChat()

    const boundedHistory = wrapper.findAll('[data-testid="chat-history-item"]')
    expect(boundedHistory).toHaveLength(30)
    expect(boundedHistory.map((item) => item.text())).toContain('容量会话 0')
    expect(boundedHistory.map((item) => item.text())).toContain('容量会话 29')
    expect(wrapper.findAll('[data-testid="user-message"]'))
      .toHaveLength(CHAT_HISTORY_LIMITS.messagesPerConversation)
    expect(wrapper.text()).not.toContain('DROP-OLDEST')
  })

  it('损坏或旧版本本地数据降级为空对话', async () => {
    vi.stubGlobal('fetch', vi.fn())
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, '{broken-json')
    const brokenMount = await mountChat()
    expect(brokenMount.text()).toContain('开始一轮对话')
    expect(brokenMount.find('[role="alert"]').exists()).toBe(false)
    brokenMount.unmount()

    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION - 1,
      currentConversationId: 'old',
      conversations: [],
    }))
    const oldVersionMount = await mountChat()
    expect(oldVersionMount.text()).toContain('开始一轮对话')
    expect(oldVersionMount.findAll('[data-testid="chat-history-item"]')).toHaveLength(0)
  })

  it('存储配额超限时保存失败给出可见提示，会话仍在页面中可用', async () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubGlobal('localStorage', quotaBlockedStorage())
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(completedResponse(TEST_RUN_ID)))
    const wrapper = await mountChat()
    expect(wrapper.find('[data-testid="chat-persistence-alert"]').exists()).toBe(false)

    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')
    await input.setValue('配额受限时也要能对话')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="chat-persistence-alert"]').text())
        .toContain('聊天记录保存失败')
    })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    expect(wrapper.get('[data-testid="user-message"]').text()).toContain('配额受限时也要能对话')
    expect(wrapper.get('[data-testid="assistant-message"]').text()).toContain('完成')
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('聊天历史保存失败'),
      expect.anything(),
    )
    warnSpy.mockRestore()
  })

  it('本地 transcript 不持久化工具参数、密钥或工具结果', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      'event: tool_call_start\n',
      'data: {"thread_id":"thread-private","sequence":1,"name":"search_videos","arguments":{"query":"安全查询","api_key":"never-persist-key"}}\n\n',
      'event: tool_call_result\n',
      'data: {"thread_id":"thread-private","sequence":2,"name":"search_videos","result":{"ok":true,"data":{"token":"never-persist-token","results":[]}}}\n\n',
      'event: final_answer\n',
      `data: ${JSON.stringify({ thread_id: 'thread-private', run_id: TEST_RUN_ID, sequence: 3, text: '安全完成，token=never-persist-answer' })}\n\n`,
      'event: done\n',
      'data: {"thread_id":"thread-private","sequence":4}\n\n',
    ].join(''))))
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue([
      '执行安全检查',
      'api_key=never-persist-message',
      'secret_key=never-persist-secret',
      'private_key=never-persist-private',
      'authorization=never-persist-authorization',
      'credential=never-persist-credential',
    ].join('，'))
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const stored = localStorage.getItem(CHAT_HISTORY_STORAGE_KEY) ?? ''
    expect(stored).toContain('安全完成')
    expect(stored).not.toContain('never-persist-key')
    expect(stored).not.toContain('never-persist-token')
    expect(stored).not.toContain('never-persist-message')
    expect(stored).not.toContain('never-persist-answer')
    expect(stored).not.toContain('never-persist-secret')
    expect(stored).not.toContain('never-persist-private')
    expect(stored).not.toContain('never-persist-authorization')
    expect(stored).not.toContain('never-persist-credential')
    expect(stored).toContain('***')
    expect(stored).not.toContain('toolCalls')
    expect(stored).not.toContain('arguments')
    expect(stored).not.toContain('result')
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

  it('Provider 缺失时仍可查看并清除本地 transcript', async () => {
    localStorage.setItem(CHAT_HISTORY_STORAGE_KEY, JSON.stringify({
      version: CHAT_HISTORY_VERSION,
      currentConversationId: 'offline-thread',
      conversations: [{
        id: 'offline-thread',
        title: '离线可见历史',
        updatedAt: '2026-08-18T08:00:00.000Z',
        threadId: 'offline-thread',
        messages: [{
          id: 'offline:user',
          role: 'user',
          text: 'Provider 异常时也要看到我',
          status: 'complete',
          runId: 'offline-run',
        }],
      }],
    }))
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
    vi.stubGlobal('fetch', vi.fn())
    const wrapper = await mountChat()

    expect(wrapper.get('[data-testid="chat-history-item"]').text()).toContain('离线可见历史')
    expect(wrapper.get('[data-testid="user-message"]').text()).toContain('Provider 异常时也要看到我')
    await wrapper.get('[data-testid="chat-clear-history"]').trigger('click')
    expect(wrapper.findAll('[data-testid="user-message"]')).toHaveLength(0)
    expect(localStorage.getItem(CHAT_HISTORY_STORAGE_KEY)).toBeNull()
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
      expect(wrapper.get('[data-testid="chat-error-kind"]').text()).toBe('对话协议错误')
      expect(wrapper.get('[data-testid="assistant-message"]').text()).not.toContain('正在生成回答')
    })
  })

  it('服务端报告对话 Provider 不可用时区分配置错误并提供设置恢复动作', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: error\n',
      'data: {"thread_id":"thread-model","sequence":1,"code":"chat_model_unavailable","message":"对话 Provider 缺少 API Key"}\n\n',
      'event: done\n',
      'data: {"thread_id":"thread-model","sequence":2}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('检查服务状态')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => {
      const assistant = wrapper.get('[data-testid="assistant-message"]')
      expect(assistant.get('[data-testid="chat-error-kind"]').text()).toBe('对话 Provider 未配置')
      expect(assistant.get('a[href="/settings#chat-provider-settings"]').text())
        .toContain('检查对话 Provider 设置')
      expect(assistant.find('[data-testid="chat-retry"]').exists()).toBe(false)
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

  it('用中文摘要展示工具成功轨迹，并只在展开后显示已再次遮罩的原始数据', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: tool_call_start\n',
      `data: ${JSON.stringify({
        thread_id: 'thread-tools',
        sequence: 1,
        name: 'search_videos',
        arguments: {
          query: '雨夜街道',
          api_key: 'start-secret',
          nested: { access_token: 'nested-start-secret' },
        },
      })}\n\n`,
      'event: tool_call_result\n',
      `data: ${JSON.stringify({
        thread_id: 'thread-tools',
        sequence: 2,
        name: 'search_videos',
        result: {
          ok: true,
          data: {
            total: 2,
            results: [],
            password: 'result-secret',
            pwd: 'short-password-secret',
          },
        },
      })}\n\n`,
      'event: final_answer\n',
      `data: ${JSON.stringify({
        thread_id: 'thread-tools',
        run_id: TEST_RUN_ID,
        sequence: 3,
        text: '找到两条候选素材。',
      })}\n\n`,
      'event: done\n',
      'data: {"thread_id":"thread-tools","sequence":4}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('查找雨夜街道')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const trace = wrapper.get('[data-testid="tool-call"]')
    expect(trace.text()).toContain('检索视频素材')
    expect(trace.text()).toContain('查询“雨夜街道”')
    expect(trace.text()).toContain('已完成，返回 2 项')
    expect(wrapper.text()).not.toContain('start-secret')
    expect(wrapper.text()).not.toContain('nested-start-secret')
    expect(wrapper.text()).not.toContain('result-secret')
    expect(wrapper.text()).not.toContain('short-password-secret')
    expect(trace.find('[data-testid="tool-raw-data"]').exists()).toBe(false)

    await trace.get('button[aria-label="展开检索视频素材的原始数据"]').trigger('click')

    const raw = trace.get('[data-testid="tool-raw-data"]').text()
    expect(raw).toContain('"api_key": "***"')
    expect(raw).toContain('"access_token": "***"')
    expect(raw).toContain('"password": "***"')
    expect(raw).toContain('"pwd": "***"')

    await wrapper.get('button[aria-label="收起工具执行过程"]').trigger('click')
    expect(wrapper.find('[data-testid="tool-call"]').exists()).toBe(false)
    await wrapper.get('button[aria-label="展开工具执行过程"]').trigger('click')
    expect(wrapper.get('[data-testid="tool-call"]').text()).toContain('检索视频素材')
  })

  it('把工具失败同时显示在对应轨迹与本轮恢复状态中', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: tool_call_start\n',
      'data: {"thread_id":"thread-tool-failure","sequence":1,"name":"retry_task","arguments":{"task_id":41}}\n\n',
      'event: tool_call_result\n',
      'data: {"thread_id":"thread-tool-failure","sequence":2,"name":"retry_task","result":{"ok":false,"error":"任务当前不可重试"}}\n\n',
      'event: error\n',
      'data: {"thread_id":"thread-tool-failure","sequence":3,"code":"tool_failure","message":"任务当前不可重试"}\n\n',
      'event: done\n',
      'data: {"thread_id":"thread-tool-failure","sequence":4}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('重试任务 41')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const trace = wrapper.get('[data-testid="tool-call"]')
    expect(trace.text()).toContain('重试任务')
    expect(trace.text()).toContain('执行失败：任务当前不可重试')
    expect(wrapper.get('[data-testid="chat-error-kind"]').text()).toBe('工具执行失败')
    expect(wrapper.get('[data-testid="chat-retry"]').text()).toBe('重试本轮')
  })

  it('把逆序返回的并行同名检索结果配回对应查询轨迹', async () => {
    const fetcher = vi.fn().mockResolvedValue(streamResponse([
      'event: tool_call_start\n',
      'data: {"thread_id":"thread-parallel","sequence":1,"name":"search_videos","arguments":{"query":"雨夜街道"}}\n\n',
      'event: tool_call_start\n',
      'data: {"thread_id":"thread-parallel","sequence":2,"name":"search_videos","arguments":{"query":"清晨公园"}}\n\n',
      'event: tool_call_result\n',
      'data: {"thread_id":"thread-parallel","sequence":3,"name":"search_videos","result":{"ok":true,"data":{"query":"清晨公园","total":2,"results":[]}}}\n\n',
      'event: tool_call_result\n',
      'data: {"thread_id":"thread-parallel","sequence":4,"name":"search_videos","result":{"ok":true,"data":{"query":"雨夜街道","total":1,"results":[]}}}\n\n',
      'event: final_answer\n',
      `data: ${JSON.stringify({ thread_id: 'thread-parallel', run_id: TEST_RUN_ID, sequence: 5, text: '检索完成' })}\n\n`,
      'event: done\n',
      'data: {"thread_id":"thread-parallel","sequence":6}\n\n',
    ].join('')))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('并行检索两个场景')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const traces = wrapper.findAll('[data-testid="tool-call"]')
    expect(traces[0]?.text()).toContain('查询“雨夜街道”')
    expect(traces[0]?.text()).toContain('已完成，返回 1 项')
    expect(traces[1]?.text()).toContain('查询“清晨公园”')
    expect(traces[1]?.text()).toContain('已完成，返回 2 项')
  })

  it('只停止当前对话回答，保留已有文本且不触发任务取消', async () => {
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    const fetcher = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller
        },
      }),
    } as Response)
    vi.stubGlobal('fetch', fetcher)
    const cancelChat = vi.spyOn(chatApi, 'cancel').mockResolvedValue({
      data: { thread_id: TEST_RUN_ID, cancelled: true },
    } as Awaited<ReturnType<typeof chatApi.cancel>>)
    const cancelTask = vi.spyOn(tasksApi, 'cancel')
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('生成较长回答')
    await input.trigger('keydown', { key: 'Enter' })
    streamController.enqueue(encodeSseEvent(1, 'text_delta', { delta: '已经生成的内容' }))
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-stop"]').attributes('disabled')).toBeUndefined())

    await wrapper.get('[data-testid="chat-stop"]').trigger('click')
    await vi.waitFor(() => expect(cancelChat).toHaveBeenCalledWith({ thread_id: TEST_RUN_ID }))
    expect(cancelTask).not.toHaveBeenCalled()

    streamController.enqueue(encodeSseEvent(2, 'done', { reason: 'cancelled' }))
    streamController.close()
    await vi.waitFor(() => {
      const assistant = wrapper.get('[data-testid="assistant-message"]')
      expect(assistant.text()).toContain('已经生成的内容')
      expect(assistant.text()).toContain('已停止')
    })
  })

  it('取消能力返回 false 时提示回答已结束或不再可取消', async () => {
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller
        },
      }),
    } as Response))
    vi.spyOn(chatApi, 'cancel').mockResolvedValue({
      data: { thread_id: TEST_RUN_ID, cancelled: false },
    } as Awaited<ReturnType<typeof chatApi.cancel>>)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('测试失效停止')
    await input.trigger('keydown', { key: 'Enter' })
    streamController.enqueue(encodeSseEvent(1, 'text_delta', { delta: '回答仍在继续' }))
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-stop"]').attributes('disabled')).toBeUndefined())
    await wrapper.get('[data-testid="chat-stop"]').trigger('click')

    await vi.waitFor(() => {
      expect(wrapper.get('[role="alert"]').text()).toContain('回答已经结束或不再可取消')
      expect(wrapper.get('[data-testid="assistant-message"]').text()).not.toContain('已停止')
    })
    streamController.enqueue(encodeSseEvent(2, 'final_answer', {
      run_id: TEST_RUN_ID,
      text: '回答正常完成',
    }))
    streamController.enqueue(encodeSseEvent(3, 'done', {}))
    streamController.close()
  })

  it('失败轮次用同一 message、thread_id 和 run_id 重放且不重复消息或事件', async () => {
    const interrupted = [
      `id: thread-retry:${TEST_RUN_ID}:1\n`,
      'event: text_delta\n',
      'data: {"thread_id":"thread-retry","sequence":1,"delta":"临时内容"}\n\n',
    ].join('')
    const replay = [
      `id: thread-retry:${TEST_RUN_ID}:1\n`,
      'event: text_delta\n',
      'data: {"thread_id":"thread-retry","sequence":1,"delta":"临时内容"}\n\n',
      `id: thread-retry:${TEST_RUN_ID}:1\n`,
      'event: text_delta\n',
      'data: {"thread_id":"thread-retry","sequence":1,"delta":"临时内容"}\n\n',
      `id: thread-retry:${TEST_RUN_ID}:2\n`,
      'event: final_answer\n',
      `data: ${JSON.stringify({
        thread_id: 'thread-retry',
        run_id: TEST_RUN_ID,
        sequence: 2,
        text: '权威恢复内容',
      })}\n\n`,
      `id: thread-retry:${TEST_RUN_ID}:3\n`,
      'event: done\n',
      'data: {"thread_id":"thread-retry","sequence":3}\n\n',
    ].join('')
    const fetcher = vi.fn()
      .mockResolvedValueOnce(streamResponse(interrupted))
      .mockResolvedValueOnce(streamResponse(replay))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('恢复这一轮')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-error-kind"]').text()).toBe('网络连接失败'))
    await wrapper.get('[data-testid="chat-retry"]').trigger('click')
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(JSON.parse(String((fetcher.mock.calls[0]?.[1] as RequestInit).body))).toEqual({
      message: '恢复这一轮',
      run_id: TEST_RUN_ID,
      thread_id: TEST_RUN_ID,
    })
    expect(JSON.parse(String((fetcher.mock.calls[1]?.[1] as RequestInit).body))).toEqual({
      message: '恢复这一轮',
      run_id: TEST_RUN_ID,
      thread_id: TEST_RUN_ID,
    })
    expect(wrapper.findAll('[data-testid="user-message"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="assistant-message"]')).toHaveLength(1)
    const assistantText = wrapper.get('[data-testid="assistant-message"]').text()
    expect(assistantText).toContain('权威恢复内容')
    expect(assistantText).not.toContain('临时内容')
  })

  it('首个 SSE 事件前网络失败仍用预先建立的 thread_id 安全重试', async () => {
    const fetcher = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(completedResponse(TEST_RUN_ID))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = await mountChat()
    const input = wrapper.get('textarea[aria-label="发送给对话 Agent 的消息"]')

    await input.setValue('首事件前失败')
    await input.trigger('keydown', { key: 'Enter' })
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-error-kind"]').text()).toBe('网络连接失败'))
    await wrapper.get('[data-testid="chat-retry"]').trigger('click')
    await vi.waitFor(() => expect(wrapper.get('[data-testid="chat-send"]').text()).toBe('发送'))

    const firstRequest = JSON.parse(String((fetcher.mock.calls[0]?.[1] as RequestInit).body))
    const retryRequest = JSON.parse(String((fetcher.mock.calls[1]?.[1] as RequestInit).body))
    expect(firstRequest).toEqual({
      message: '首事件前失败',
      run_id: TEST_RUN_ID,
      thread_id: TEST_RUN_ID,
    })
    expect(retryRequest).toEqual(firstRequest)
  })

  it('空对话工作区没有明显可访问性违规', async () => {
    vi.stubGlobal('fetch', vi.fn())
    await mountChat()

    expect(await accessibilityViolationIds(document.body, true)).toEqual([])
  })
})
