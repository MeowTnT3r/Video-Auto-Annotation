import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { knowledgeApi } from '@/api'
import { useSettingStore } from '@/stores/setting'
import type { KnowledgeReingestResponse } from '@/types'
import { apiErrorMessage, isCancelledRequest } from '@/utils/apiErrors'

type ModelFeedback = {
  state: 'success' | 'error'
  message: string
}

export function useEmbeddingKnowledgeSettings() {
  const settingStore = useSettingStore()
  const model = ref('')
  const savedModel = ref('')
  const savingModel = ref(false)
  const reingestRequired = ref(false)
  const confirmingReingest = ref(false)
  const reingesting = ref(false)
  const reingestSummary = ref<KnowledgeReingestResponse | null>(null)
  const reingestError = ref('')
  const feedback = ref<ModelFeedback | null>(null)

  let saveController: AbortController | undefined
  let reingestController: AbortController | undefined

  const authoritativeModel = computed(() => (
    settingStore.settings.find((setting) => setting.key === 'embedding_model')?.value
  ))
  const hasLoadedModel = computed(() => authoritativeModel.value !== undefined)
  const settingsLoading = computed(() => settingStore.loading)
  const modelChanged = computed(() => (
    hasLoadedModel.value && model.value.trim() !== savedModel.value
  ))

  watch(
    authoritativeModel,
    (value) => {
      if (savingModel.value || value === undefined) return
      const loaded = value?.trim() ?? ''
      model.value = loaded
      savedModel.value = loaded
      feedback.value = null
      reingestRequired.value = false
    },
    { immediate: true, flush: 'sync' },
  )

  async function saveModel() {
    if (!hasLoadedModel.value || savingModel.value || reingesting.value) return
    const submittedModel = model.value.trim()
    if (submittedModel === savedModel.value) {
      feedback.value = {
        state: 'success',
        message: '嵌入模型没有变化，无需保存或重新入库。',
      }
      return
    }
    if (!submittedModel) {
      feedback.value = { state: 'error', message: '嵌入模型名称不能为空。' }
      return
    }

    const controller = new AbortController()
    saveController = controller
    savingModel.value = true
    feedback.value = null
    try {
      await settingStore.updateSetting('embedding_model', submittedModel, controller.signal)
      if (controller.signal.aborted || saveController !== controller) return
      model.value = submittedModel
      savedModel.value = submittedModel
      reingestRequired.value = true
      reingestSummary.value = null
      reingestError.value = ''
      feedback.value = { state: 'success', message: '嵌入模型已保存。' }
    } catch (error) {
      if (!isCancelledRequest(error) && saveController === controller) {
        feedback.value = {
          state: 'error',
          message: apiErrorMessage(error, '嵌入模型保存失败，请稍后重试。'),
        }
      }
    } finally {
      if (saveController === controller) saveController = undefined
      savingModel.value = false
    }
  }

  async function runBulkReingest() {
    if (!hasLoadedModel.value || reingesting.value) return
    const controller = new AbortController()
    reingestController = controller
    reingesting.value = true
    confirmingReingest.value = false
    reingestSummary.value = null
    reingestError.value = ''
    try {
      const { data } = await knowledgeApi.reingestAll(controller.signal)
      if (controller.signal.aborted || reingestController !== controller) return
      reingestSummary.value = data
      if (data.failed === 0) reingestRequired.value = false
    } catch (error) {
      if (!isCancelledRequest(error) && reingestController === controller) {
        reingestError.value = apiErrorMessage(
          error,
          '批量重新入库失败，请检查知识库服务后重试。',
        )
      }
    } finally {
      if (reingestController === controller) reingestController = undefined
      reingesting.value = false
    }
  }

  onBeforeUnmount(() => {
    saveController?.abort()
    reingestController?.abort()
  })

  return {
    model,
    hasLoadedModel,
    settingsLoading,
    modelChanged,
    savingModel,
    feedback,
    reingestRequired,
    confirmingReingest,
    reingesting,
    reingestSummary,
    reingestError,
    saveModel,
    runBulkReingest,
  }
}
