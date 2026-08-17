import { onBeforeUnmount, ref } from 'vue'

import { settingsApi } from '@/api'
import {
  assessChatProviderConfiguration,
  redactChatProviderFeedback,
  type ChatProviderReadiness,
} from '@/utils/chatProviderSettings'
import { apiErrorMessage, isCancelledRequest } from '@/utils/apiErrors'

export type ChatProviderStatus =
  | { state: 'idle' | 'loading' }
  | ChatProviderReadiness
  | { state: 'error'; message: string }

export function useChatProviderStatus() {
  const status = ref<ChatProviderStatus>({ state: 'idle' })
  let controller: AbortController | undefined

  async function loadStatus() {
    controller?.abort()
    const requestController = new AbortController()
    controller = requestController
    status.value = { state: 'loading' }
    try {
      const { data } = await settingsApi.list(requestController.signal)
      if (requestController.signal.aborted || controller !== requestController) return
      status.value = assessChatProviderConfiguration(data.settings)
    } catch (error) {
      if (!isCancelledRequest(error) && controller === requestController) {
        status.value = {
          state: 'error',
          message: redactChatProviderFeedback(
            apiErrorMessage(error, '暂时无法确认对话 Provider 配置。'),
            '',
          ),
        }
      }
    } finally {
      if (controller === requestController) controller = undefined
    }
  }

  onBeforeUnmount(() => controller?.abort())

  return { status, loadStatus }
}
