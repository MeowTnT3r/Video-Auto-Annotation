import { computed, ref, watch } from 'vue'

import { useLatestRequestController } from '@/composables/useLatestRequestController'
import { useSettingStore } from '@/stores/setting'
import { apiErrorMessage, isCancelledRequest } from '@/utils/apiErrors'
import { readMaxWorkers } from '@/utils/processingSettings'

type Feedback = { state: 'success' | 'error'; message: string }

export function useProcessingSettings() {
  const settingStore = useSettingStore()
  const maxWorkers = ref(5)
  const savingWorkers = ref(false)
  const workerFeedback = ref<Feedback | null>(null)
  const workersRequest = useLatestRequestController()

  watch(
    () => settingStore.settings,
    (settings) => {
      maxWorkers.value = readMaxWorkers(settings)
      workerFeedback.value = null
    },
    { immediate: true },
  )

  async function saveMaxWorkers() {
    if (savingWorkers.value) return
    if (!Number.isInteger(maxWorkers.value) || maxWorkers.value < 1 || maxWorkers.value > 10) {
      workerFeedback.value = { state: 'error', message: '最大并发数必须是 1 至 10 的整数。' }
      return
    }
    savingWorkers.value = true
    workerFeedback.value = null
    const controller = workersRequest.begin()
    try {
      await settingStore.updateSetting('max_workers', String(maxWorkers.value), controller.signal)
      if (workersRequest.isCurrent(controller)) {
        workerFeedback.value = { state: 'success', message: '最大并发数已保存。' }
      }
    } catch (error) {
      if (!isCancelledRequest(error) && workersRequest.isCurrent(controller)) {
        workerFeedback.value = {
          state: 'error',
          message: apiErrorMessage(error, '最大并发数保存失败，请稍后重试。'),
        }
      }
    } finally {
      if (workersRequest.finish(controller)) savingWorkers.value = false
    }
  }

  return {
    hasSettings: computed(() => settingStore.settings.length > 0),
    maxWorkers,
    savingWorkers,
    workerFeedback,
    saveMaxWorkers,
  }
}
