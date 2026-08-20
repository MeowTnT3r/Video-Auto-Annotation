import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { settingsApi } from '@/api'
import type { Setting } from '@/types'
import SettingsView from '@/views/SettingsView.vue'

const setting = (id: number, key: string, value: string, encrypted = false): Setting => ({
  id,
  key,
  value,
  encrypted,
  updated_at: '2026-08-17T08:00:00Z',
})

const chatSettings = [
  setting(10, 'chat_base_url', 'https://chat.example/v1'),
  setting(11, 'chat_model', 'chat-primary'),
  setting(12, 'chat_api_key', 'cha******key', true),
  setting(13, 'chat_timeout_seconds', '60'),
]

async function mountSettings() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/settings', name: 'Settings', component: SettingsView }],
  })
  await router.push('/settings')
  await router.isReady()
  const host = defineComponent({
    components: { RouterView },
    template: '<router-view />',
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return wrapper
}

describe('对话 Provider 设置路由流程', () => {
  beforeEach(() => {
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: { settings: chatSettings.map((item) => ({ ...item })), total: chatSettings.length },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  it('用户保存完整配置时保留未修改的掩码密钥', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(20, key, data.value, key === 'chat_api_key'),
    } as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    expect(wrapper.get('#chat-provider-settings').text()).toContain('对话 Provider')
    expect((wrapper.get('input[name="chat_base_url"]').element as HTMLInputElement).value)
      .toBe('https://chat.example/v1')
    expect((wrapper.get('input[name="chat_api_key"]').element as HTMLInputElement).value)
      .toBe('cha******key')

    await wrapper.get('input[name="chat_model"]').setValue('chat-next')
    await wrapper.get('input[name="chat_timeout_seconds"]').setValue('90')
    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(
      'chat_base_url',
      { value: 'https://chat.example/v1' },
      expect.any(AbortSignal),
    )
    expect(update).toHaveBeenCalledWith(
      'chat_model',
      { value: 'chat-next' },
      expect.any(AbortSignal),
    )
    expect(update).toHaveBeenCalledWith(
      'chat_timeout_seconds',
      { value: '90' },
      expect.any(AbortSignal),
    )
    expect(update.mock.calls.some(([key]) => key === 'chat_api_key')).toBe(false)
    expect(wrapper.get('[data-testid="chat-provider-save-success"]').text())
      .toContain('对话 Provider 设置已保存')
  })

  it('用户输入新密钥时才提交明文且失败反馈不会泄露凭据', async () => {
    const replacement = 'new-chat-secret'
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => {
      if (key === 'chat_api_key') {
        return Promise.reject({
          response: { data: { detail: `chat_api_key=${data.value} 保存失败` } },
        })
      }
      return Promise.resolve({
        data: setting(20, key, data.value),
      }) as ReturnType<typeof settingsApi.update>
    })
    const wrapper = await mountSettings()

    await wrapper.get('input[name="chat_api_key"]').setValue(replacement)
    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(
      'chat_api_key',
      { value: replacement },
      expect.any(AbortSignal),
    )
    const chatSection = wrapper.get('#chat-provider-settings').text()
    expect(chatSection).toContain('chat_api_key=***')
    expect(chatSection).not.toContain(replacement)
  })

  it('新密钥保存成功后恢复为掩码且后续保存不会重复提交明文', async () => {
    const replacement = 'replacement-chat-secret'
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(20, key, key === 'chat_api_key' ? 'rep********ret' : data.value, key === 'chat_api_key'),
    } as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('input[name="chat_api_key"]').setValue(replacement)
    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect((wrapper.get('input[name="chat_api_key"]').element as HTMLInputElement).value)
      .toBe('rep********ret')
    expect(wrapper.get('[data-testid="chat-provider-save-success"]').text())
      .toContain('对话 Provider 设置已保存')

    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()
    expect(update.mock.calls.filter(([key]) => key === 'chat_api_key')).toHaveLength(1)
  })

  it('用户明确清空密钥时提交空值且不会提交掩码文本', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(20, key, data.value, key === 'chat_api_key'),
    } as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="clear-chat-provider-secret"]').trigger('click')
    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(
      'chat_api_key',
      { value: '' },
      expect.any(AbortSignal),
    )
    expect(update.mock.calls.some(([key, data]) => (
      key === 'chat_api_key' && data.value.includes('*')
    ))).toBe(false)
  })

  it('地址、模型与超时无效时在字段附近提示且不发送保存请求', async () => {
    const update = vi.spyOn(settingsApi, 'update')
    const wrapper = await mountSettings()

    await wrapper.get('input[name="chat_base_url"]').setValue('ftp://chat.example')
    await wrapper.get('input[name="chat_model"]').setValue('   ')
    await wrapper.get('input[name="chat_timeout_seconds"]').setValue('0')
    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="chat-base-url-error"]').text())
      .toContain('HTTP 或 HTTPS')
    expect(wrapper.get('[data-testid="chat-model-error"]').text()).toContain('模型不能为空')
    expect(wrapper.get('[data-testid="chat-timeout-error"]').text()).toContain('大于 0')
    expect(update).not.toHaveBeenCalled()
  })

  it('服务端设置错误会映射到对应字段而不是只显示全局失败', async () => {
    vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => {
      if (key === 'chat_model') {
        return Promise.reject({
          response: { data: { detail: 'chat_model 不能只包含空白字符。' } },
        })
      }
      return Promise.resolve({ data: setting(20, key, data.value) }) as ReturnType<typeof settingsApi.update>
    })
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="save-chat-provider"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="chat-model-error"]').text())
      .toContain('chat_model 不能只包含空白字符')
    expect(wrapper.get('[data-testid="chat-provider-save-error"]').text())
      .toContain('请检查标出的字段')
  })

  it('对话设置重新加载失败不会清空视觉 Provider 的未提交编辑', async () => {
    const visionPreset = {
      name: 'vision-primary',
      type: 'openai_compatible',
      base_url: 'https://vision.example/v1',
      model: 'vision-v1',
      api_key: '***',
      capabilities: {
        supports_image_base64: true,
        supports_image_url: false,
        supports_video_url: false,
        max_images: 8,
        max_payload_bytes: 4194304,
      },
    }
    vi.mocked(settingsApi.list).mockResolvedValue({
      data: {
        settings: [
          ...chatSettings,
          setting(30, 'provider_presets', JSON.stringify([visionPreset]), true),
          setting(31, 'provider_current', 'vision-primary'),
          setting(32, 'provider_fallback_chain', JSON.stringify(['vision-primary'])),
        ],
        total: 7,
      },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
    const wrapper = await mountSettings()

    const visionModel = wrapper.get('input[name="presets.0.model"]')
    await visionModel.setValue('vision-unsaved')
    vi.mocked(settingsApi.list).mockRejectedValueOnce(
      new Error('对话区段暂时不可用 Authorization: Bearer load-secret'),
    )
    await wrapper.get('button[data-testid="reload-chat-provider"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="chat-provider-load-error"]').text())
      .toContain('对话区段暂时不可用')
    expect(wrapper.get('[data-testid="chat-provider-load-error"]').text())
      .toContain('Authorization: Bearer ***')
    expect(wrapper.get('[data-testid="chat-provider-load-error"]').text())
      .not.toContain('load-secret')
    expect((visionModel.element as HTMLInputElement).value).toBe('vision-unsaved')
    expect(visionModel.attributes('disabled')).toBeUndefined()
  })
})
