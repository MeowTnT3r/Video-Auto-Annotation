import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { knowledgeApi, settingsApi } from '@/api'
import { accessibilityViolationIds } from '@/test/accessibility'
import type { Setting } from '@/types'
import SettingsView from '@/views/SettingsView.vue'

const setting = (id: number, key: string, value: string, encrypted = false): Setting => ({
  id,
  key,
  value,
  encrypted,
  updated_at: '2026-08-17T08:00:00Z',
})

const presets = [
  {
    name: 'primary',
    type: 'openai_compatible',
    base_url: 'https://primary.example/v1',
    model: 'vision-primary',
    api_key: 'pri******key',
    capabilities: {
      supports_image_base64: true,
      supports_image_url: true,
      supports_video_url: false,
      max_images: 12,
      max_payload_bytes: 8388608,
      future_transport: 'keep-me',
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

const settings = [
  setting(1, 'provider_presets', JSON.stringify(presets), true),
  setting(2, 'provider_current', 'primary'),
  setting(3, 'provider_fallback_chain', JSON.stringify(['primary', 'backup'])),
  setting(4, 'max_workers', '5'),
  setting(5, 'embedding_model', 'BAAI/bge-small-zh-v1.5'),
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
    template: `
      <n-message-provider>
        <n-dialog-provider>
          <router-view />
        </n-dialog-provider>
      </n-message-provider>
    `,
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return wrapper
}

describe('视觉分析 Provider 设置路由流程', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: { settings: settings.map((item) => ({ ...item })), total: settings.length },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  it('用户加载设置后可查看结构化预置、当前 Provider、能力与降级链', async () => {
    const wrapper = await mountSettings()

    expect(wrapper.get('h2').text()).toBe('视觉分析 Provider')
    expect((wrapper.get('input[name="presets.0.name"]').element as HTMLInputElement).value).toBe('primary')
    expect((wrapper.get('input[name="presets.0.base_url"]').element as HTMLInputElement).value).toBe('https://primary.example/v1')
    expect((wrapper.get('input[name="presets.0.model"]').element as HTMLInputElement).value).toBe('vision-primary')
    expect((wrapper.get('select[name="current-provider"]').element as HTMLSelectElement).value).toBe('primary')
    const fallbackRows = wrapper.get('[aria-label="降级链顺序"]').findAll('li')
    expect(fallbackRows[0]?.text()).toContain('primary')
    expect(fallbackRows[1]?.text()).toContain('backup')
    expect((wrapper.get('input[name="presets.0.capabilities.max_images"]').element as HTMLInputElement).value).toBe('12')
  })

  it('用户保存结构化编辑时保留未知字段与未修改掩码并只提交新密钥明文', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value, key === 'provider_presets'),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('input[name="presets.0.model"]').setValue('vision-primary-v2')
    await wrapper.get('input[name="presets.0.api_key"]').setValue('new-primary-secret')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    const presetsCall = update.mock.calls.find(([key]) => key === 'provider_presets')
    expect(presetsCall).toBeDefined()
    const submitted = JSON.parse(presetsCall![1].value)
    expect(submitted[0]).toMatchObject({
      name: 'primary',
      model: 'vision-primary-v2',
      api_key: 'new-primary-secret',
      deployment_region: 'cn-north',
    })
    expect(submitted[0].capabilities.future_transport).toBe('keep-me')
    expect(submitted[1].api_key).toBe('***')
    expect(update).toHaveBeenCalledWith('provider_current', { value: 'primary' }, expect.any(AbortSignal))
    expect(update).toHaveBeenCalledWith('provider_fallback_chain', {
      value: JSON.stringify(['primary', 'backup']),
    }, expect.any(AbortSignal))
    expect(wrapper.text()).toContain('Provider 设置已保存')
    expect(wrapper.text()).not.toContain('new-primary-secret')
  })

  it('提交前同时指出重复名称与降级链非法引用且不发送请求', async () => {
    const update = vi.spyOn(settingsApi, 'update')
    const wrapper = await mountSettings()

    await wrapper.get('input[name="presets.1.name"]').setValue('primary')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')

    const validation = wrapper.get('[data-testid="provider-validation"]')
    expect(validation.text()).toContain('预置名称不能重复：primary')
    expect(validation.text()).toContain('降级链引用了不存在的预置：backup')
    expect(update).not.toHaveBeenCalled()
  })

  it('用户可以切换当前 Provider 并调整降级链顺序后保存', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value, key === 'provider_presets'),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('select[name="current-provider"]').setValue('backup')
    await wrapper.get('button[data-testid="move-fallback-1-up"]').trigger('click')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith('provider_current', { value: 'backup' }, expect.any(AbortSignal))
    expect(update).toHaveBeenCalledWith('provider_fallback_chain', {
      value: JSON.stringify(['backup', 'primary']),
    }, expect.any(AbortSignal))
    const fallbackRows = wrapper.get('[aria-label="降级链顺序"]').findAll('li')
    expect(fallbackRows[0]?.text()).toContain('backup')
    expect(fallbackRows[1]?.text()).toContain('primary')
  })

  it('用户诊断指定预置时不修改当前 Provider 并看到通过结果', async () => {
    const testProvider = vi.spyOn(settingsApi, 'testProvider').mockResolvedValue({
      data: { success: true, message: 'Provider 连通性测试通过（model: vision-backup）' },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    const update = vi.spyOn(settingsApi, 'update')
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-1"]').trigger('click')
    await flushPromises()

    expect(testProvider).toHaveBeenCalledWith('backup', expect.any(AbortSignal))
    expect((wrapper.get('select[name="current-provider"]').element as HTMLSelectElement).value).toBe('primary')
    expect(update).not.toHaveBeenCalled()
    const diagnostic = wrapper.get('[data-testid="provider-diagnostic-1"]')
    expect(diagnostic.attributes('role')).toBe('status')
    expect(diagnostic.text()).toContain('连通性测试通过')
    expect(diagnostic.text()).toContain('vision-backup')
  })

  it('用户可以新增结构化预置并将其加入降级链', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value, key === 'provider_presets'),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="add-provider-preset"]').trigger('click')
    await wrapper.get('input[name="presets.2.name"]').setValue('archive')
    await wrapper.get('input[name="presets.2.type"]').setValue('openai_compatible')
    await wrapper.get('input[name="presets.2.base_url"]').setValue('https://archive.example/v1')
    await wrapper.get('input[name="presets.2.model"]').setValue('vision-archive')
    await wrapper.get('button[data-testid="add-fallback-2"]').trigger('click')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    const presetsCall = update.mock.calls.find(([key]) => key === 'provider_presets')
    const submitted = JSON.parse(presetsCall![1].value)
    expect(submitted[2]).toMatchObject({
      name: 'archive',
      type: 'openai_compatible',
      base_url: 'https://archive.example/v1',
      model: 'vision-archive',
    })
    expect(update).toHaveBeenCalledWith('provider_fallback_chain', {
      value: JSON.stringify(['primary', 'backup', 'archive']),
    }, expect.any(AbortSignal))
  })

  it('移除全部预置后会提示缺失配置且不会保存非法状态', async () => {
    const update = vi.spyOn(settingsApi, 'update')
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="remove-provider-1"]').trigger('click')
    await wrapper.get('button[data-testid="remove-provider-0"]').trigger('click')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')

    expect(wrapper.get('[data-testid="provider-validation"]').text()).toContain('至少需要一个 Provider 预置')
    expect(wrapper.text()).toContain('尚未配置视觉分析 Provider')
    expect(update).not.toHaveBeenCalled()
  })

  it('预置重命名后可以移除失效引用并以新名称重新加入降级链', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value, key === 'provider_presets'),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('input[name="presets.1.name"]').setValue('archive')
    await wrapper.get('input[name="presets.1.api_key"]').setValue('archive-secret')
    await wrapper.get('button[data-testid="remove-fallback-1"]').trigger('click')
    await wrapper.get('button[data-testid="add-fallback-1"]').trigger('click')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith('provider_fallback_chain', {
      value: JSON.stringify(['primary', 'archive']),
    }, expect.any(AbortSignal))
  })

  it.each([
    'Provider 配置无效：缺少 API Key',
    'Provider 连通性测试失败：连接超时',
  ])('指定预置诊断失败时保留已加载设置并明确显示“%s”', async (message) => {
    vi.spyOn(settingsApi, 'testProvider').mockResolvedValue({
      data: { success: false, message },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-0"]').trigger('click')
    await flushPromises()

    const diagnostic = wrapper.get('[data-testid="provider-diagnostic-0"]')
    expect(diagnostic.attributes('role')).toBe('alert')
    expect(diagnostic.text()).toContain(message)
    expect((wrapper.get('input[name="presets.1.model"]').element as HTMLInputElement).value).toBe('vision-backup')
  })

  it('保存失败不会清空已加载设置或在反馈中泄露新密钥', async () => {
    vi.spyOn(settingsApi, 'update').mockRejectedValue({
      response: { data: { detail: '拒绝保存 new-primary-secret' } },
    })
    const wrapper = await mountSettings()

    await wrapper.get('input[name="presets.0.api_key"]').setValue('new-primary-secret')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Provider 设置保存失败')
    expect(wrapper.text()).toContain('拒绝保存 ***')
    expect(wrapper.text()).not.toContain('new-primary-secret')
    expect((wrapper.get('input[name="presets.1.model"]').element as HTMLInputElement).value).toBe('vision-backup')
    expect(wrapper.get('button[data-testid="test-provider-1"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('保存 Provider 设置后可测试当前配置')
  })

  it('重新加载失败时保留当前表单并使保存与诊断状态继续独立可用', async () => {
    const wrapper = await mountSettings()
    vi.mocked(settingsApi.list).mockRejectedValueOnce(new Error('后端暂时不可用'))

    await wrapper.get('button[data-testid="reload-provider-settings"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="provider-load-error"]').text()).toContain('后端暂时不可用')
    expect((wrapper.get('input[name="presets.0.model"]').element as HTMLInputElement).value).toBe('vision-primary')
    expect(wrapper.get('button[data-testid="save-provider-settings"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('button[data-testid="test-provider-1"]').attributes('disabled')).toBeUndefined()
  })

  it('视觉 Provider 重设计后仍可单独保存既有最大并发设置', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('input[name="max_workers"]').setValue('7')
    await wrapper.get('button[data-testid="save-max-workers"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith('max_workers', { value: '7' }, expect.any(AbortSignal))
    expect(wrapper.text()).toContain('最大并发数已保存')
  })

  it('预置存在未保存编辑时不会用旧数据库配置给出误导诊断', async () => {
    const testProvider = vi.spyOn(settingsApi, 'testProvider')
    const wrapper = await mountSettings()

    await wrapper.get('input[name="presets.0.model"]').setValue('unsaved-model')

    expect(wrapper.get('button[data-testid="test-provider-0"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('保存 Provider 设置后可测试当前配置')
    expect(testProvider).not.toHaveBeenCalled()
  })

  it('首次加载使用与最终路由和预置区域同构的静态骨架', async () => {
    let resolveList!: (value: Awaited<ReturnType<typeof settingsApi.list>>) => void
    vi.mocked(settingsApi.list).mockReturnValue(new Promise((resolve) => {
      resolveList = resolve
    }))

    const wrapper = await mountSettings()

    const skeleton = wrapper.get('[data-testid="provider-loading-skeleton"]')
    expect(skeleton.find('[role="group"][aria-label="正在加载运行路由"]').exists()).toBe(true)
    expect(skeleton.findAll('[role="group"][aria-label="正在加载 Provider 预置"]')).toHaveLength(2)

    resolveList({
      data: { settings: settings.map((item) => ({ ...item })), total: settings.length },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
    await flushPromises()
  })

  it('离开设置路由会取消重新加载请求以免过期响应覆盖其他页面', async () => {
    const wrapper = await mountSettings()
    const signals: AbortSignal[] = []
    vi.mocked(settingsApi.list).mockImplementation((signal) => {
      if (signal) signals.push(signal)
      return new Promise(() => undefined)
    })

    await wrapper.get('button[data-testid="reload-provider-settings"]').trigger('click')
    expect(signals).toHaveLength(1)
    expect(signals[0]?.aborted).toBe(false)

    wrapper.unmount()
    expect(signals[0]?.aborted).toBe(true)
  })

  it('移除正在诊断的预置会取消请求且旧结果不会显示到其他预置', async () => {
    let diagnosticSignal: AbortSignal | undefined
    let resolveDiagnostic!: (value: Awaited<ReturnType<typeof settingsApi.testProvider>>) => void
    vi.spyOn(settingsApi, 'testProvider').mockImplementation((_provider, signal) => {
      diagnosticSignal = signal
      return new Promise((resolve) => { resolveDiagnostic = resolve })
    })
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-1"]').trigger('click')
    await wrapper.get('button[data-testid="remove-provider-1"]').trigger('click')
    expect(diagnosticSignal?.aborted).toBe(true)

    resolveDiagnostic({
      data: { success: true, message: '不应显示到其他预置' },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    await flushPromises()

    expect(wrapper.find('[data-testid^="provider-diagnostic-"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('不应显示到其他预置')
    expect((wrapper.get('input[name="presets.0.name"]').element as HTMLInputElement).value).toBe('primary')
  })

  it('Provider 返回的诊断消息也会遮罩疑似凭据', async () => {
    vi.spyOn(settingsApi, 'testProvider').mockResolvedValue({
      data: { success: false, message: '连接失败 api_key=leaked-secret Authorization: Bearer another-secret' },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-0"]').trigger('click')
    await flushPromises()

    const message = wrapper.get('[data-testid="provider-diagnostic-0"]').text()
    expect(message).toContain('api_key=***')
    expect(message).toContain('Authorization: Bearer ***')
    expect(message).not.toContain('leaked-secret')
    expect(message).not.toContain('another-secret')
  })

  it('Provider 以自然语言返回 API Key 时仍不会泄露凭据', async () => {
    vi.spyOn(settingsApi, 'testProvider').mockResolvedValue({
      data: { success: false, message: 'Incorrect API key provided: sk-secret-value' },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-0"]').trigger('click')
    await flushPromises()

    const message = wrapper.get('[data-testid="provider-diagnostic-0"]').text()
    expect(message).toContain('Incorrect API key provided: ***')
    expect(message).not.toContain('sk-secret-value')
  })

  it('保存编辑后的同名预置会取消旧配置的在途诊断', async () => {
    let diagnosticSignal: AbortSignal | undefined
    let resolveDiagnostic!: (value: Awaited<ReturnType<typeof settingsApi.testProvider>>) => void
    vi.spyOn(settingsApi, 'testProvider').mockImplementation((_provider, signal) => {
      diagnosticSignal = signal
      return new Promise((resolve) => { resolveDiagnostic = resolve })
    })
    vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => Promise.resolve({
      data: setting(10, key, data.value, key === 'provider_presets'),
    } as unknown as Awaited<ReturnType<typeof settingsApi.update>>))
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="test-provider-0"]').trigger('click')
    await wrapper.get('input[name="presets.0.model"]').setValue('vision-primary-v2')
    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    expect(diagnosticSignal?.aborted).toBe(true)
    resolveDiagnostic({
      data: { success: true, message: '旧配置诊断不应显示' },
    } as Awaited<ReturnType<typeof settingsApi.testProvider>>)
    await flushPromises()

    expect(wrapper.find('[data-testid="provider-diagnostic-0"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('旧配置诊断不应显示')
  })

  it('保存期间锁定全部 Provider 编辑与重新加载并提交同一配置版本', async () => {
    let resolveFirst!: () => void
    const update = vi.spyOn(settingsApi, 'update').mockImplementation((key, data) => {
      if (key === 'provider_presets') {
        return new Promise<Awaited<ReturnType<typeof settingsApi.update>>>((resolve) => {
          resolveFirst = () => resolve({
            data: setting(10, key, data.value, true),
          } as Awaited<ReturnType<typeof settingsApi.update>>)
        })
      }
      return Promise.resolve({ data: setting(10, key, data.value) }) as ReturnType<typeof settingsApi.update>
    })
    const wrapper = await mountSettings()
    const initialListCalls = vi.mocked(settingsApi.list).mock.calls.length
    await wrapper.get('input[name="presets.0.model"]').setValue('snapshot-model')
    await wrapper.get('select[name="current-provider"]').setValue('backup')
    await wrapper.get('button[data-testid="move-fallback-1-up"]').trigger('click')

    await wrapper.get('button[data-testid="save-provider-settings"]').trigger('click')
    await flushPromises()

    const lockedControls = [
      'button[data-testid="reload-provider-settings"]',
      'select[name="current-provider"]',
      'button[data-testid="move-fallback-0-down"]',
      'input[name="presets.0.model"]',
      'button[data-testid="add-provider-preset"]',
      'button[data-testid="remove-provider-0"]',
    ]
    for (const selector of lockedControls) {
      expect((wrapper.get(selector).element as HTMLElement).matches(':disabled')).toBe(true)
    }
    await wrapper.get('button[data-testid="reload-provider-settings"]').trigger('click')
    await wrapper.get('button[data-testid="add-provider-preset"]').trigger('click')
    expect(settingsApi.list).toHaveBeenCalledTimes(initialListCalls)
    expect(wrapper.findAll('article.provider-preset')).toHaveLength(2)

    resolveFirst()
    await flushPromises()

    const submittedPresets = JSON.parse(update.mock.calls[0]![1].value)
    expect(submittedPresets[0].model).toBe('snapshot-model')
    expect(update.mock.calls[1]?.[1].value).toBe('backup')
    expect(update.mock.calls[2]?.[1].value).toBe(JSON.stringify(['backup', 'primary']))
  })
})

describe('嵌入模型与批量重新入库设置流程', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    vi.spyOn(settingsApi, 'list').mockResolvedValue({
      data: { settings: settings.map((item) => ({ ...item })), total: settings.length },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
  })

  it('展示当前嵌入模型且未实际变更时不写设置或提示重新入库', async () => {
    const update = vi.spyOn(settingsApi, 'update')
    const wrapper = await mountSettings()

    const modelInput = wrapper.get('input[name="embedding_model"]')
    expect((modelInput.element as HTMLInputElement).value).toBe('BAAI/bge-small-zh-v1.5')

    await wrapper.get('button[data-testid="save-embedding-model"]').trigger('click')
    await flushPromises()

    expect(update).not.toHaveBeenCalledWith(
      'embedding_model',
      expect.anything(),
      expect.anything(),
    )
    expect(wrapper.text()).toContain('嵌入模型没有变化，无需保存或重新入库。')
    expect(wrapper.find('[data-testid="embedding-reingest-required"]').exists()).toBe(false)
  })

  it('实际变更保存成功后提示知识库需要批量重新入库', async () => {
    const update = vi.spyOn(settingsApi, 'update').mockResolvedValue({
      data: setting(5, 'embedding_model', 'BAAI/bge-m3'),
    } as Awaited<ReturnType<typeof settingsApi.update>>)
    const wrapper = await mountSettings()

    await wrapper.get('input[name="embedding_model"]').setValue('  BAAI/bge-m3  ')

    const changeWarning = wrapper.get('[data-testid="embedding-model-change-warning"]')
    expect(changeWarning.text()).toContain('保存此变更后')
    expect(changeWarning.text()).toContain('批量重新入库')
    expect(update).not.toHaveBeenCalled()

    await wrapper.get('button[data-testid="save-embedding-model"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(
      'embedding_model',
      { value: 'BAAI/bge-m3' },
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).toContain('嵌入模型已保存。')
    const notice = wrapper.get('[data-testid="embedding-reingest-required"]')
    expect(notice.text()).toContain('知识库仍使用旧模型生成的嵌入')
    expect(notice.text()).toContain('批量重新入库')
  })

  it('权威设置加载完成前不展示默认模型且禁用保存与重新入库', async () => {
    let resolveList!: (value: Awaited<ReturnType<typeof settingsApi.list>>) => void
    vi.mocked(settingsApi.list).mockReturnValue(new Promise((resolve) => {
      resolveList = resolve
    }))

    const wrapper = await mountSettings()

    const modelInput = wrapper.get('input[name="embedding_model"]')
    expect((modelInput.element as HTMLInputElement).value).toBe('')
    expect(modelInput.attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[data-testid="save-embedding-model"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[data-testid="request-bulk-reingest"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="embedding-settings-unavailable"]').text()).toContain('正在加载')

    resolveList({
      data: { settings: settings.map((item) => ({ ...item })), total: settings.length },
    } as Awaited<ReturnType<typeof settingsApi.list>>)
    await flushPromises()

    expect((modelInput.element as HTMLInputElement).value).toBe('BAAI/bge-small-zh-v1.5')
    expect(modelInput.attributes('disabled')).toBeUndefined()
  })

  it('权威设置首次加载失败时不冒充默认配置且保持危险操作禁用', async () => {
    vi.mocked(settingsApi.list).mockRejectedValueOnce(new Error('后端暂时不可用'))

    const wrapper = await mountSettings()

    const modelInput = wrapper.get('input[name="embedding_model"]')
    expect((modelInput.element as HTMLInputElement).value).toBe('')
    expect(modelInput.attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[data-testid="save-embedding-model"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[data-testid="request-bulk-reingest"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="embedding-settings-unavailable"]').text()).toContain('尚未加载')
  })

  it('批量重新入库必须单独确认且取消确认不会发送请求', async () => {
    const reingestAll = vi.spyOn(knowledgeApi, 'reingestAll')
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="request-bulk-reingest"]').trigger('click')

    const confirmation = wrapper.get('[data-testid="bulk-reingest-confirmation"]')
    expect(confirmation.text()).toContain('全部标注记录')
    expect(confirmation.text()).toContain('可能耗时较长')

    await confirmation.get('button[data-testid="cancel-bulk-reingest"]').trigger('click')

    expect(reingestAll).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="bulk-reingest-confirmation"]').exists()).toBe(false)
  })

  it('执行期间显示真实状态并防止重复启动，完成后展示服务端汇总', async () => {
    let resolveReingest!: (value: Awaited<ReturnType<typeof knowledgeApi.reingestAll>>) => void
    const reingestAll = vi.spyOn(knowledgeApi, 'reingestAll').mockReturnValue(
      new Promise((resolve) => { resolveReingest = resolve }),
    )
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="request-bulk-reingest"]').trigger('click')
    const confirm = wrapper.get('button[data-testid="confirm-bulk-reingest"]')
    await confirm.trigger('click')
    await confirm.trigger('click')

    expect(reingestAll).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('正在批量重新入库')
    expect(wrapper.get('button[data-testid="request-bulk-reingest"]').attributes('disabled')).toBeDefined()

    resolveReingest({
      data: { total: 5, indexed: 3, skipped: 2, failed: 0 },
    } as Awaited<ReturnType<typeof knowledgeApi.reingestAll>>)
    await flushPromises()

    const summary = wrapper.get('[data-testid="bulk-reingest-summary"]')
    expect(summary.text()).toContain('总计5')
    expect(summary.text()).toContain('已入库3')
    expect(summary.text()).toContain('已跳过2')
    expect(summary.text()).toContain('失败0')
  })

  it('部分失败时展示服务端失败明细且不伪装为全量成功', async () => {
    vi.spyOn(knowledgeApi, 'reingestAll').mockResolvedValue({
      data: {
        total: 3,
        indexed: 1,
        skipped: 1,
        failed: 1,
        failures: [{
          annotation_id: 42,
          file_name: 'broken.mp4',
          reason: '入库失败: 嵌入 Provider 响应超时',
        }],
      },
    } as Awaited<ReturnType<typeof knowledgeApi.reingestAll>>)
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="request-bulk-reingest"]').trigger('click')
    await wrapper.get('button[data-testid="confirm-bulk-reingest"]').trigger('click')
    await flushPromises()

    const summary = wrapper.get('[data-testid="bulk-reingest-summary"]')
    expect(summary.text()).toContain('批量重新入库完成，但有 1 条失败')
    const failure = wrapper.get('[data-testid="bulk-reingest-failure-42"]')
    expect(failure.text()).toContain('broken.mp4')
    expect(failure.text()).toContain('嵌入 Provider 响应超时')
    expect(wrapper.get('button[data-testid="request-bulk-reingest"]').attributes('disabled')).toBeUndefined()
  })

  it('嵌入模型保存失败时保留用户输入且不提示知识库已失效', async () => {
    vi.spyOn(settingsApi, 'update').mockRejectedValue({
      response: { data: { detail: '嵌入模型配置无法保存' } },
    })
    const wrapper = await mountSettings()

    await wrapper.get('input[name="embedding_model"]').setValue('BAAI/bge-m3')
    await wrapper.get('button[data-testid="save-embedding-model"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('嵌入模型配置无法保存')
    expect((wrapper.get('input[name="embedding_model"]').element as HTMLInputElement).value).toBe('BAAI/bge-m3')
    expect(wrapper.text()).not.toContain('嵌入模型已保存。')
    expect(wrapper.find('[data-testid="embedding-reingest-required"]').exists()).toBe(false)
  })

  it('批量重新入库请求失败时保留设置上下文、失败原因和重试入口', async () => {
    vi.spyOn(knowledgeApi, 'reingestAll').mockRejectedValue({
      response: { data: { detail: '知识库不可用: 嵌入模型加载失败' } },
    })
    const wrapper = await mountSettings()

    await wrapper.get('button[data-testid="request-bulk-reingest"]').trigger('click')
    await wrapper.get('button[data-testid="confirm-bulk-reingest"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="bulk-reingest-error"]').text()).toContain('嵌入模型加载失败')
    expect((wrapper.get('input[name="embedding_model"]').element as HTMLInputElement).value).toBe('BAAI/bge-small-zh-v1.5')
    expect(wrapper.find('[data-testid="bulk-reingest-summary"]').exists()).toBe(false)
    expect(wrapper.get('button[data-testid="request-bulk-reingest"]').attributes('disabled')).toBeUndefined()
  })

  it('设置页没有明显的自动可访问性违规', async () => {
    const wrapper = await mountSettings()
    expect(await accessibilityViolationIds(wrapper.element)).toEqual([])
  })
})
