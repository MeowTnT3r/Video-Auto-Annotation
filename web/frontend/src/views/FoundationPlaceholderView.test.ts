import { flushPromises, mount } from '@vue/test-utils'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { settingsApi } from '@/api'
import type { Setting } from '@/types'
import FoundationPlaceholderView from '@/views/FoundationPlaceholderView.vue'

const setting = (id: number, key: string, value: string, encrypted = false): Setting => ({
  id,
  key,
  value,
  encrypted,
  updated_at: '2026-08-17T08:00:00Z',
})

describe('对话入口配置恢复流程', () => {
  beforeEach(() => {
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: {
        settings: [
          setting(1, 'chat_base_url', ''),
          setting(2, 'chat_model', 'chat-primary'),
          setting(3, 'chat_api_key', '***', true),
          setting(4, 'chat_timeout_seconds', '60'),
        ],
        total: 4,
      },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  it('配置缺失时指出缺失字段并跳转到对话 Provider 设置区段', async () => {
    const settingsTarget = defineComponent({ template: '<div id="settings-target">设置页</div>' })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: '/chat',
          name: 'Chat',
          component: FoundationPlaceholderView,
          meta: { capability: 'chat' },
        },
        { path: '/settings', name: 'Settings', component: settingsTarget },
      ],
    })
    await router.push('/chat')
    await router.isReady()
    const host = defineComponent({
      components: { RouterView },
      template: '<router-view />',
    })
    const wrapper = mount(host, {
      attachTo: document.body,
      global: { plugins: [router, naive] },
    })
    await flushPromises()

    const missing = wrapper.get('[data-testid="chat-provider-missing"]')
    expect(missing.text()).toContain('服务地址')
    const recovery = wrapper.get('[data-testid="configure-chat-provider"]')
    expect(recovery.attributes('href')).toBe('/settings#chat-provider-settings')

    await recovery.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/settings#chat-provider-settings')
  })
})
