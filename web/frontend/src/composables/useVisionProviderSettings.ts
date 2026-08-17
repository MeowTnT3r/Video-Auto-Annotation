import { computed, onBeforeUnmount, reactive, ref } from 'vue'

import { useSettingStore } from '@/stores/setting'
import type { ProviderPreset } from '@/types'
import {
  createProviderPreset,
  isCancelledRequest,
  maskPlaintextSecrets,
  readableProviderError,
  readMaxWorkers,
  readVisionProviderConfiguration,
  redactProviderFeedback,
  serializeVisionProviderConfiguration,
  validateVisionProviderConfiguration,
  type VisionProviderConfiguration,
} from '@/utils/providerSettings'

type Diagnostic = { state: 'success' | 'error'; message: string }
type Feedback = { state: 'success' | 'error'; message: string }

export function useVisionProviderSettings() {
  const settingStore = useSettingStore()
  const presets = ref<ProviderPreset[]>([])
  const currentProvider = ref('')
  const fallbackChain = ref<string[]>([])
  const maxWorkers = ref(5)
  const hasLoadedConfiguration = ref(false)
  const loadError = ref('')
  const saveError = ref('')
  const saveSuccess = ref('')
  const saving = ref(false)
  const showValidation = ref(false)
  const savingWorkers = ref(false)
  const workerFeedback = ref<Feedback | null>(null)
  const testingProviders = reactive(new Set<ProviderPreset>())
  const diagnostics = reactive(new Map<ProviderPreset, Diagnostic>())
  const savedSnapshot = ref('')

  let loadController: AbortController | undefined
  let saveController: AbortController | undefined
  let workersController: AbortController | undefined
  const diagnosticControllers = new Map<ProviderPreset, AbortController>()

  const configuration = (): VisionProviderConfiguration => ({
    presets: presets.value,
    currentProvider: currentProvider.value,
    fallbackChain: fallbackChain.value,
  })
  const validationErrors = computed(() => validateVisionProviderConfiguration(configuration()))
  const isDirty = computed(() => hasLoadedConfiguration.value
    && savedSnapshot.value !== serializeVisionProviderConfiguration(configuration()))

  function abortDiagnostics() {
    for (const controller of diagnosticControllers.values()) controller.abort()
    diagnosticControllers.clear()
    testingProviders.clear()
  }

  async function loadConfiguration() {
    loadController?.abort()
    const controller = new AbortController()
    loadController = controller
    loadError.value = ''
    try {
      await settingStore.fetchSettings(controller.signal)
      if (controller.signal.aborted || loadController !== controller) return
      const loaded = readVisionProviderConfiguration(settingStore.settings)
      presets.value = loaded.presets
      currentProvider.value = loaded.currentProvider
      fallbackChain.value = loaded.fallbackChain
      maxWorkers.value = readMaxWorkers(settingStore.settings)
      savedSnapshot.value = serializeVisionProviderConfiguration(loaded)
      hasLoadedConfiguration.value = true
      saveError.value = ''
      saveSuccess.value = ''
      showValidation.value = false
      workerFeedback.value = null
      abortDiagnostics()
      diagnostics.clear()
    } catch (error) {
      if (!isCancelledRequest(error) && loadController === controller) {
        loadError.value = readableProviderError(
          error,
          '无法读取 Provider 设置，请稍后重试。',
          presets.value,
        )
      }
    } finally {
      if (loadController === controller) loadController = undefined
    }
  }

  async function saveConfiguration() {
    if (saving.value || settingStore.loading) return
    showValidation.value = true
    if (validationErrors.value.length) return
    saving.value = true
    saveError.value = ''
    saveSuccess.value = ''
    const controller = new AbortController()
    saveController = controller
    try {
      await settingStore.updateSetting(
        'provider_presets',
        JSON.stringify(presets.value),
        controller.signal,
      )
      await settingStore.updateSetting('provider_current', currentProvider.value, controller.signal)
      await settingStore.updateSetting(
        'provider_fallback_chain',
        JSON.stringify(fallbackChain.value),
        controller.signal,
      )
      maskPlaintextSecrets(presets.value)
      savedSnapshot.value = serializeVisionProviderConfiguration(configuration())
      saveSuccess.value = 'Provider 设置已保存。'
      diagnostics.clear()
    } catch (error) {
      if (!isCancelledRequest(error)) {
        saveError.value = readableProviderError(
          error,
          '无法保存 Provider 设置，请检查配置后重试。',
          presets.value,
        )
      }
    } finally {
      if (saveController === controller) saveController = undefined
      saving.value = false
    }
  }

  async function saveMaxWorkers() {
    if (savingWorkers.value) return
    if (!Number.isInteger(maxWorkers.value) || maxWorkers.value < 1 || maxWorkers.value > 10) {
      workerFeedback.value = { state: 'error', message: '最大并发数必须是 1 至 10 的整数。' }
      return
    }
    savingWorkers.value = true
    workerFeedback.value = null
    const controller = new AbortController()
    workersController = controller
    try {
      await settingStore.updateSetting('max_workers', String(maxWorkers.value), controller.signal)
      workerFeedback.value = { state: 'success', message: '最大并发数已保存。' }
    } catch (error) {
      if (!isCancelledRequest(error)) {
        workerFeedback.value = {
          state: 'error',
          message: readableProviderError(error, '最大并发数保存失败，请稍后重试。', presets.value),
        }
      }
    } finally {
      if (workersController === controller) workersController = undefined
      savingWorkers.value = false
    }
  }

  function moveFallback(index: number, direction: -1 | 1) {
    const target = index + direction
    if (target < 0 || target >= fallbackChain.value.length) return
    const next = [...fallbackChain.value]
    const current = next[index]
    const adjacent = next[target]
    if (current === undefined || adjacent === undefined) return
    next[index] = adjacent
    next[target] = current
    fallbackChain.value = next
  }

  function removeFallback(index: number) {
    fallbackChain.value = fallbackChain.value.filter((_, position) => position !== index)
  }

  function addPreset() {
    presets.value.push(createProviderPreset())
    saveSuccess.value = ''
  }

  function addFallback(index: number) {
    const name = presets.value[index]?.name.trim()
    if (!name || fallbackChain.value.includes(name)) return
    fallbackChain.value = [...fallbackChain.value, name]
  }

  function removePreset(index: number) {
    const removed = presets.value[index]
    if (!removed) return
    diagnosticControllers.get(removed)?.abort()
    diagnosticControllers.delete(removed)
    testingProviders.delete(removed)
    diagnostics.delete(removed)
    presets.value.splice(index, 1)
    fallbackChain.value = fallbackChain.value.filter((name) => name !== removed.name)
    if (currentProvider.value === removed.name) currentProvider.value = ''
    saveSuccess.value = ''
  }

  async function testPreset(preset: ProviderPreset) {
    if (!presets.value.includes(preset) || !preset.name.trim() || testingProviders.has(preset) || isDirty.value) return
    diagnosticControllers.get(preset)?.abort()
    const controller = new AbortController()
    diagnosticControllers.set(preset, controller)
    testingProviders.add(preset)
    diagnostics.delete(preset)
    const testedName = preset.name
    try {
      const result = await settingStore.testProvider(testedName, controller.signal)
      if (controller.signal.aborted
        || diagnosticControllers.get(preset) !== controller
        || !presets.value.includes(preset)
        || preset.name !== testedName) return
      diagnostics.set(preset, {
        state: result.success ? 'success' : 'error',
        message: redactProviderFeedback(
          result.message || (result.success ? 'Provider 连通性测试通过。' : 'Provider 连通性测试失败。'),
          presets.value,
        ),
      })
    } catch (error) {
      if (!isCancelledRequest(error) && diagnosticControllers.get(preset) === controller
        && presets.value.includes(preset)) {
        diagnostics.set(preset, {
          state: 'error',
          message: readableProviderError(
            error,
            'Provider 连通性测试失败，请检查端点、模型与密钥。',
            presets.value,
          ),
        })
      }
    } finally {
      if (diagnosticControllers.get(preset) === controller) {
        diagnosticControllers.delete(preset)
        testingProviders.delete(preset)
      }
    }
  }

  onBeforeUnmount(() => {
    loadController?.abort()
    saveController?.abort()
    workersController?.abort()
    abortDiagnostics()
  })

  return {
    presets,
    currentProvider,
    fallbackChain,
    maxWorkers,
    hasLoadedConfiguration,
    loading: computed(() => settingStore.loading),
    loadError,
    saveError,
    saveSuccess,
    saving,
    showValidation,
    validationErrors,
    isDirty,
    savingWorkers,
    workerFeedback,
    testingProviders,
    diagnostics,
    loadConfiguration,
    saveConfiguration,
    saveMaxWorkers,
    moveFallback,
    removeFallback,
    addPreset,
    addFallback,
    removePreset,
    testPreset,
  }
}
