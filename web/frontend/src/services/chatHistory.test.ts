import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  CHAT_HISTORY_STORAGE_KEY,
  CHAT_HISTORY_VERSION,
  loadChatHistory,
  saveChatHistory,
} from '@/services/chatHistory'
import type { ChatConversation, ChatHistoryState } from '@/services/chatHistory'
import type { ChatMessage } from '@/stores/chat'

class FakeStorage implements Storage {
  mode: 'ok' | 'quota' = 'ok'
  private backing = new Map<string, string>()

  get length() { return this.backing.size }
  key(index: number) { return [...this.backing.keys()][index] ?? null }
  getItem(key: string) { return this.backing.get(key) ?? null }
  setItem(key: string, value: string) {
    if (this.mode === 'quota') throw new DOMException('配额已满', 'QuotaExceededError')
    this.backing.set(key, value)
  }
  removeItem(key: string) { this.backing.delete(key) }
  clear() { this.backing.clear() }
}

function message(id: string, overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    id,
    role: 'user',
    text: `正文 ${id}`,
    status: 'complete',
    runId: id.split(':')[0] ?? id,
    toolCalls: [],
    ...overrides,
  }
}

function conversation(id: string, overrides: Partial<ChatConversation> = {}): ChatConversation {
  return {
    id,
    title: `对话 ${id}`,
    updatedAt: '2026-08-18T08:00:00.000Z',
    threadId: id,
    messages: [message(`${id}:user`)],
    ...overrides,
  }
}

function historyState(partial: Partial<ChatHistoryState> = {}): ChatHistoryState {
  return {
    conversations: partial.conversations ?? [],
    folders: partial.folders ?? [],
    ...(partial.currentConversationId ? { currentConversationId: partial.currentConversationId } : {}),
  }
}

function persistedPayload(conversations: unknown[], extra: Record<string, unknown> = {}) {
  return JSON.stringify({ version: CHAT_HISTORY_VERSION, conversations, ...extra })
}

describe('chatHistory 本地持久化健壮性', () => {
  let storage: FakeStorage
  let warnSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    storage = new FakeStorage()
    warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
  })

  afterEach(() => {
    warnSpy.mockRestore()
  })

  it('保存后载入完整还原会话、文件夹与当前会话指针', () => {
    const original = historyState({
      currentConversationId: 'conv-new',
      conversations: [
        conversation('conv-new', {
          updatedAt: '2026-08-18T09:00:00.000Z',
          messages: [
            message('conv-new:user'),
            message('conv-new:assistant', { role: 'assistant', status: 'complete' }),
          ],
        }),
        conversation('conv-old', {
          updatedAt: '2026-08-18T08:00:00.000Z',
          threadId: undefined,
        }),
      ],
      folders: [{ id: 'folder-1', name: '剪辑项目', createdAt: '2026-08-18T08:00:00.000Z' }],
    })

    expect(saveChatHistory(original, storage)).toBe(true)

    const loaded = loadChatHistory(storage)
    expect(loaded.currentConversationId).toBe('conv-new')
    expect(loaded.conversations.map((item) => item.id)).toEqual(['conv-new', 'conv-old'])
    expect(loaded.conversations[0]?.messages).toEqual([
      message('conv-new:user'),
      message('conv-new:assistant', { role: 'assistant', status: 'complete' }),
    ])
    expect(loaded.conversations[1]).not.toHaveProperty('threadId')
    expect(loaded.folders).toEqual(original.folders)
    expect(warnSpy).not.toHaveBeenCalled()
  })

  it('保存遇到配额超限时告警且不破坏既有历史数据', () => {
    const existingRaw = persistedPayload([conversation('conv-kept')])
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, existingRaw)
    storage.mode = 'quota'

    expect(saveChatHistory(historyState({
      currentConversationId: 'conv-new',
      conversations: [conversation('conv-new')],
    }), storage)).toBe(false)

    expect(storage.getItem(CHAT_HISTORY_STORAGE_KEY)).toBe(existingRaw)
    expect(warnSpy).toHaveBeenCalledTimes(1)
    expect(String(warnSpy.mock.calls[0]?.[0])).toContain('聊天历史保存失败')
  })

  it('单条对话损坏时只丢弃该条，其余历史完整加载', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, persistedPayload([
      conversation('conv-kept-a'),
      { id: 'conv-broken' },
      conversation('conv-kept-b'),
    ]))

    const loaded = loadChatHistory(storage)
    expect(loaded.conversations.map((item) => item.id)).toEqual(['conv-kept-a', 'conv-kept-b'])
    expect(warnSpy).toHaveBeenCalledTimes(1)
  })

  it('会话内单条消息损坏时只丢弃该条消息，会话本身保留', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, persistedPayload([
      {
        ...conversation('conv-mixed'),
        messages: [
          message('conv-mixed:user'),
          { id: 'conv-mixed:bad', role: 'assistant', text: 42, status: 'complete', runId: 'conv-mixed' },
          message('conv-mixed:assistant', { role: 'assistant' }),
        ],
      },
    ]))

    const loaded = loadChatHistory(storage)
    expect(loaded.conversations).toHaveLength(1)
    expect(loaded.conversations[0]?.id).toBe('conv-mixed')
    expect(loaded.conversations[0]?.messages.map((item) => item.id))
      .toEqual(['conv-mixed:user', 'conv-mixed:assistant'])
    expect(warnSpy).toHaveBeenCalledTimes(1)
    expect(String(warnSpy.mock.calls[0]?.[0])).toContain('conv-mixed')
  })

  it('文件夹条目损坏时只丢弃该条，会话与有效文件夹保留', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, persistedPayload(
      [conversation('conv-kept')],
      {
        folders: [
          { id: 'folder-ok', name: '有效文件夹', createdAt: '2026-08-18T08:00:00.000Z' },
          { id: 'folder-bad', name: '' },
        ],
        currentConversationId: 'conv-kept',
      },
    ))

    const loaded = loadChatHistory(storage)
    expect(loaded.conversations.map((item) => item.id)).toEqual(['conv-kept'])
    expect(loaded.folders.map((item) => item.id)).toEqual(['folder-ok'])
    expect(loaded.currentConversationId).toBe('conv-kept')
    expect(warnSpy).toHaveBeenCalled()
  })

  it('全部对话损坏时载入为空态，且空态保存不执行清空性写入', () => {
    const corruptedRaw = persistedPayload([{ id: 'conv-broken-a' }, { title: '缺少 id' }])
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, corruptedRaw)

    const loaded = loadChatHistory(storage)
    expect(loaded.conversations).toEqual([])

    expect(saveChatHistory(historyState(), storage)).toBe(true)
    expect(storage.getItem(CHAT_HISTORY_STORAGE_KEY)).toBe(corruptedRaw)
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('清空性写入'),
    )
  })

  it('存储内容不是有效 JSON 时按空历史载入且不覆盖原始数据', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, '{broken-json')

    expect(loadChatHistory(storage).conversations).toEqual([])
    expect(warnSpy).toHaveBeenCalled()

    expect(saveChatHistory(historyState({ folders: [{ id: 'f', name: '夹', createdAt: '2026-08-18T08:00:00.000Z' }] }), storage))
      .toBe(true)
    expect(storage.getItem(CHAT_HISTORY_STORAGE_KEY)).toBe('{broken-json')
  })

  it('存储中仍有可解析会话时空态保存正常写回，删除最后一轮对话不受阻', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, persistedPayload(
      [conversation('conv-last')],
      { currentConversationId: 'conv-last' },
    ))

    expect(saveChatHistory(historyState(), storage)).toBe(true)
    const stored = JSON.parse(storage.getItem(CHAT_HISTORY_STORAGE_KEY) ?? '{}')
    expect(stored.conversations).toEqual([])
    expect(stored.currentConversationId).toBeUndefined()
  })

  it('载入得到有效会话后，保存会以可解析状态正常写回', () => {
    storage.setItem(CHAT_HISTORY_STORAGE_KEY, persistedPayload([{ id: 'conv-broken' }]))

    expect(loadChatHistory(storage).conversations).toEqual([])
    expect(saveChatHistory(historyState({
      conversations: [conversation('conv-fresh')],
    }), storage)).toBe(true)

    const stored = JSON.parse(storage.getItem(CHAT_HISTORY_STORAGE_KEY) ?? '{}')
    expect(stored.conversations.map((item: { id: string }) => item.id)).toEqual(['conv-fresh'])
  })
})
