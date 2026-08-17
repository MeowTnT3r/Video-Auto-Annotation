import { ref } from 'vue'

import { settingsApi } from '@/api'
import { useLatestRequestController } from '@/composables/useLatestRequestController'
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
  const request = useLatestRequestController()

  async function loadStatus() {
    const controller = request.begin()
    status.value = { state: 'loading' }
    try {
      const { data } = await settingsApi.list(controller.signal)
      if (!request.isCurrent(controller)) return
      status.value = assessChatProviderConfiguration(data.settings)
    } catch (error) {
      if (!isCancelledRequest(error) && request.isCurrent(controller)) {
        status.value = {
          state: 'error',
          message: redactChatProviderFeedback(
            apiErrorMessage(error, '暂时无法确认对话 Provider 配置。'),
            '',
          ),
        }
      }
    } finally {
      request.finish(controller)
    }
  }

  return { status, loadStatus }
}
