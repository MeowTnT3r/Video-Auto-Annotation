import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { settingsApi } from '@/api'
import { useVisionProviderSettings } from '@/composables/useVisionProviderSettings'
import type { ProviderPreset, Setting } from '@/types'

const setting = (id: number, key: string, value: string, encrypted = false): Setting => ({
  id,
  key,
  value,
  encrypted,
  updated_at: '2026-08-17T08:00:00Z',
})

const initialPresets: ProviderPreset[] = [
  {
    name: 'primary',
    type: 'openai_compatible',
    base_url: 'https://primary.example/v1',
    model: 'vision-primary',
    api_key: '***',
    capabilities: {
      supports_image_base64: true,
      supports_image_url: true,
      supports_video_url: false,
      max_images: 12,
      max_payload_bytes: 8388608,
    },
    deployment_region: 'cn-north',
  },
  {
    name: 'backup',
    type: 'openai_compatible',
    base_url: 'https://backup.example/v1',
    model: 'vision-backup',
    api_key: '***',
    capabilities: {
      supports_image_base64: true,
      supports_image_url: false,
      supports_video_url: false,
      max_images: 8,
      max_payload_bytes: 4194304,
    },
  },
]

const initialSettings = [
  setting(1, 'provider_presets', JSON.stringify(initialPresets), true),
  setting(2, 'provider_current', 'primary'),
  setting(3, 'provider_fallback_chain', JSON.stringify(['primary', 'backup'])),
]

type HarnessState = {
  presets: ProviderPreset[]
  currentProvider: string
  fallbackChain: string[]
  isDirty: boolean
  saveError: string
  saveSuccess: string
  loadConfiguration: () => Promise<void>
  saveConfiguration: () => Promise<void>
  clearPresetSecret: (preset: ProviderPreset) => void
}

async function mountComposable() {
  const Harness = defineComponent({
    setup: useVisionProviderSettings,
    template: '<div />',
  })
  const wrapper = mount(Harness, { global: { plugins: [createPinia()] } })
  const state = wrapper.vm as unknown as HarnessState
  await state.loadConfiguration()
  await flushPromises()
  return { wrapper, state }
}

describe('useVisionProviderSettings 保存快照', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: {
        settings: initialSettings.map((item) => ({ ...item })),
        total: initialSettings.length,
      },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  it('程序化并发修改不会进入提交快照或被成功收尾覆盖', async () => {
    let resolveFirst!: () => void
    const update = vi.spyOn(settingsApi, 'updateProviderConfiguration').mockImplementation(() => (
      new Promise<Awaited<ReturnType<typeof settingsApi.updateProviderConfiguration>>>((resolve) => {
        resolveFirst = () => resolve({
          data: { settings: initialSettings, total: initialSettings.length },
        } as Awaited<ReturnType<typeof settingsApi.updateProviderConfiguration>>)
      })
    ))
    const { state } = await mountComposable()
    state.presets[0]!.model = 'captured-model'
    state.presets[0]!.api_key = 'captured-secret'
    state.currentProvider = 'backup'
    state.fallbackChain = ['backup', 'primary']

    const savePromise = state.saveConfiguration()
    await flushPromises()

    state.presets[0]!.model = 'later-model'
    state.presets[0]!.api_key = 'later-secret'
    state.currentProvider = 'primary'
    state.fallbackChain = ['primary']
    resolveFirst()
    await savePromise
    await flushPromises()

    const submitted = update.mock.calls[0]![0]
    expect(submitted.presets[0]).toMatchObject({
      model: 'captured-model',
      api_key: 'captured-secret',
      deployment_region: 'cn-north',
    })
    expect(submitted.current_provider).toBe('backup')
    expect(submitted.fallback_chain).toEqual(['backup', 'primary'])
    expect(update).toHaveBeenCalledTimes(1)
    expect(state.presets[0]).toMatchObject({ model: 'later-model', api_key: 'later-secret' })
    expect(state.currentProvider).toBe('primary')
    expect(state.fallbackChain).toEqual(['primary'])
    expect(state.isDirty).toBe(true)
    expect(state.saveSuccess).toContain('后续修改仍未保存')
  })

  it('组合请求失败时不产生虚假成功或把组合配置标记为 clean', async () => {
    vi.spyOn(settingsApi, 'updateProviderConfiguration').mockRejectedValue(
      new Error('Provider 组合配置保存失败'),
    )
    const { state } = await mountComposable()
    state.presets[0]!.model = 'unsaved-after-failure'

    await state.saveConfiguration()
    await flushPromises()

    expect(state.saveSuccess).toBe('')
    expect(state.saveError).toContain('保存失败')
    expect(state.isDirty).toBe(true)
    expect(state.presets[0]!.model).toBe('unsaved-after-failure')
    expect(state.presets).toHaveLength(2)
  })

  it('用户明确清空密钥时提交空值而不是回显掩码', async () => {
    const update = vi.spyOn(settingsApi, 'updateProviderConfiguration').mockResolvedValue({
      data: { settings: initialSettings, total: initialSettings.length },
    } as Awaited<ReturnType<typeof settingsApi.updateProviderConfiguration>>)
    const { state } = await mountComposable()

    state.clearPresetSecret(state.presets[0]!)
    await state.saveConfiguration()
    await flushPromises()

    expect(update.mock.calls[0]![0].presets[0]!.api_key).toBe('')
    expect(state.presets[0]!.api_key).toBe('')
  })

  it('组件卸载后忽略迟到的保存结果', async () => {
    let resolveSave!: () => void
    vi.spyOn(settingsApi, 'updateProviderConfiguration').mockImplementation(() => (
      new Promise<Awaited<ReturnType<typeof settingsApi.updateProviderConfiguration>>>((resolve) => {
        resolveSave = () => resolve({
          data: { settings: initialSettings, total: initialSettings.length },
        } as Awaited<ReturnType<typeof settingsApi.updateProviderConfiguration>>)
      })
    ))
    const { wrapper, state } = await mountComposable()
    state.presets[0]!.api_key = 'late-secret'

    const savePromise = state.saveConfiguration()
    await flushPromises()
    wrapper.unmount()
    resolveSave()
    await savePromise
    await flushPromises()

    expect(state.saveSuccess).toBe('')
    expect(state.presets[0]!.api_key).toBe('late-secret')
  })
})
