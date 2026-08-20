<template>
  <section
    id="chat-provider-settings"
    class="chat-provider-settings"
    aria-labelledby="chat-provider-heading"
  >
    <header class="settings-intro">
      <div>
        <p class="settings-eyebrow">Agent 对话</p>
        <h2 id="chat-provider-heading">对话 Provider</h2>
        <p>单独配置对话使用的 OpenAI 兼容端点，不影响视觉分析 Provider 与降级链。</p>
      </div>
      <div class="settings-primary-actions">
        <button
          type="button"
          class="secondary-action"
          data-testid="reload-chat-provider"
          :disabled="loading || saving"
          @click="loadConfiguration"
        >
          {{ loading ? '正在加载' : '重新加载' }}
        </button>
        <button
          type="button"
          class="primary-action"
          data-testid="save-chat-provider"
          :disabled="loading || saving || !loaded"
          @click="saveConfiguration"
        >
          {{ saving ? '正在保存' : '保存对话设置' }}
        </button>
      </div>
    </header>

    <div v-if="loading && !loaded" class="settings-loading-skeleton" role="status">
      正在加载对话 Provider 设置
    </div>

    <div
      v-if="loadError"
      class="settings-feedback is-error"
      data-testid="chat-provider-load-error"
      role="alert"
    >
      <strong>对话 Provider 设置加载失败</strong>
      <span>{{ loadError }}</span>
      <button type="button" class="text-action" :disabled="saving" @click="loadConfiguration">
        重新加载
      </button>
    </div>

    <form v-if="loaded" class="chat-provider-form" @submit.prevent="saveConfiguration">
      <div
        v-if="saveError"
        class="settings-feedback is-error"
        data-testid="chat-provider-save-error"
        role="alert"
      >
        <strong>对话 Provider 设置保存失败</strong>
        <span>{{ saveError }}</span>
      </div>
      <div
        v-else-if="saveSuccess"
        class="settings-feedback is-success"
        data-testid="chat-provider-save-success"
        role="status"
      >
        {{ saveSuccess }}
      </div>

      <div class="provider-fields">
        <label class="field-control is-wide">
          <span>服务地址</span>
          <input
            v-model="configuration.baseUrl"
            name="chat_base_url"
            type="url"
            autocomplete="url"
            :disabled="saving"
            :aria-invalid="showValidation && Boolean(validationErrors.baseUrl)"
            aria-describedby="chat-base-url-error"
          />
          <small
            v-if="showValidation && validationErrors.baseUrl"
            id="chat-base-url-error"
            class="field-error"
            data-testid="chat-base-url-error"
          >{{ validationErrors.baseUrl }}</small>
        </label>
        <label class="field-control">
          <span>模型</span>
          <input
            v-model="configuration.model"
            name="chat_model"
            type="text"
            autocomplete="off"
            :disabled="saving"
            :aria-invalid="showValidation && Boolean(validationErrors.model)"
            aria-describedby="chat-model-error"
          />
          <small
            v-if="showValidation && validationErrors.model"
            id="chat-model-error"
            class="field-error"
            data-testid="chat-model-error"
          >{{ validationErrors.model }}</small>
        </label>
        <label class="field-control">
          <span>超时（秒）</span>
          <input
            v-model="configuration.timeoutSeconds"
            name="chat_timeout_seconds"
            type="number"
            min="0.1"
            step="0.1"
            :disabled="saving"
            :aria-invalid="showValidation && Boolean(validationErrors.timeoutSeconds)"
            aria-describedby="chat-timeout-error"
          />
          <small
            v-if="showValidation && validationErrors.timeoutSeconds"
            id="chat-timeout-error"
            class="field-error"
            data-testid="chat-timeout-error"
          >{{ validationErrors.timeoutSeconds }}</small>
        </label>
        <label class="field-control is-wide">
          <span>API Key</span>
          <input
            :value="configuration.apiKey.value"
            name="chat_api_key"
            type="password"
            autocomplete="new-password"
            :disabled="saving"
            :aria-invalid="showValidation && Boolean(validationErrors.apiKey)"
            aria-describedby="chat-api-key-help chat-api-key-error"
            @input="editApiKey"
          />
          <small id="chat-api-key-help">掩码表示现有密钥未修改；只有输入新明文时才会替换。</small>
          <button
            type="button"
            class="text-action"
            data-testid="clear-chat-provider-secret"
            :disabled="saving || configuration.apiKey.state === 'missing' || configuration.apiKey.state === 'cleared'"
            @click="clearApiKey"
          >清空已存密钥</button>
          <small
            v-if="showValidation && validationErrors.apiKey"
            id="chat-api-key-error"
            class="field-error"
          >{{ validationErrors.apiKey }}</small>
        </label>
      </div>
    </form>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { settingsApi } from '@/api'
import { useLatestRequestController } from '@/composables/useLatestRequestController'
import {
  CHAT_PROVIDER_KEYS,
  chatProviderFieldForError,
  redactChatProviderFeedback,
  readChatProviderConfiguration,
  validateChatProviderConfiguration,
  type ChatProviderConfiguration,
  type ChatProviderFieldErrors,
} from '@/utils/chatProviderSettings'
import { apiErrorMessage, isCancelledRequest } from '@/utils/apiErrors'

const configuration = reactive<ChatProviderConfiguration>({
  baseUrl: '',
  model: '',
  apiKey: { state: 'missing', value: '' },
  timeoutSeconds: '60',
})
const loaded = ref(false)
const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const saveError = ref('')
const saveSuccess = ref('')
const showValidation = ref(false)
const serverFieldErrors = reactive<ChatProviderFieldErrors>({})
const clientValidationErrors = computed(() => validateChatProviderConfiguration(configuration))
const validationErrors = computed(() => ({
  ...clientValidationErrors.value,
  ...serverFieldErrors,
}))
const loadRequest = useLatestRequestController()
const saveRequest = useLatestRequestController()

async function loadConfiguration() {
  if (saving.value) return
  const controller = loadRequest.begin()
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await settingsApi.list(controller.signal)
    if (!loadRequest.isCurrent(controller)) return
    Object.assign(configuration, readChatProviderConfiguration(data.settings))
    loaded.value = true
    saveError.value = ''
    saveSuccess.value = ''
    showValidation.value = false
  } catch (error) {
    if (!isCancelledRequest(error) && loadRequest.isCurrent(controller)) {
      loadError.value = redactChatProviderFeedback(
        apiErrorMessage(error, '无法读取对话 Provider 设置，请稍后重试。'),
        configuration.apiKey.value,
      )
    }
  } finally {
    if (loadRequest.finish(controller)) loading.value = false
  }
}

function editApiKey(event: Event) {
  const value = (event.target as HTMLInputElement).value
  configuration.apiKey = value
    ? { state: 'replacement', value }
    : { state: 'cleared', value: '' }
}

function clearApiKey() {
  configuration.apiKey = { state: 'cleared', value: '' }
}

async function saveConfiguration() {
  if (saving.value || !loaded.value) return
  for (const key of Object.keys(serverFieldErrors) as Array<keyof ChatProviderFieldErrors>) {
    delete serverFieldErrors[key]
  }
  showValidation.value = true
  if (Object.keys(clientValidationErrors.value).length > 0) return
  saving.value = true
  saveError.value = ''
  saveSuccess.value = ''
  const submission = Object.freeze({
    baseUrl: configuration.baseUrl.trim(),
    model: configuration.model.trim(),
    timeoutSeconds: String(configuration.timeoutSeconds).trim(),
    apiKey: configuration.apiKey.state === 'replacement'
      ? configuration.apiKey.value
      : configuration.apiKey.state === 'cleared' ? '' : null,
  })
  const controller = saveRequest.begin()
  try {
    await settingsApi.update(
      CHAT_PROVIDER_KEYS.baseUrl,
      { value: submission.baseUrl },
      controller.signal,
    )
    await settingsApi.update(
      CHAT_PROVIDER_KEYS.model,
      { value: submission.model },
      controller.signal,
    )
    await settingsApi.update(
      CHAT_PROVIDER_KEYS.timeoutSeconds,
      { value: submission.timeoutSeconds },
      controller.signal,
    )
    if (submission.apiKey !== null) {
      const { data } = await settingsApi.update(
        CHAT_PROVIDER_KEYS.apiKey,
        { value: submission.apiKey },
        controller.signal,
      )
      configuration.apiKey = data.value
        ? { state: 'saved', value: data.value }
        : { state: 'missing', value: '' }
    }
    saveSuccess.value = '对话 Provider 设置已保存。'
  } catch (error) {
    if (!isCancelledRequest(error)) {
      const message = redactChatProviderFeedback(
        apiErrorMessage(error, '无法保存对话 Provider 设置，请稍后重试。'),
        submission.apiKey ?? configuration.apiKey.value,
      )
      const field = chatProviderFieldForError(message)
      if (field) {
        serverFieldErrors[field] = message
        saveError.value = '保存失败，请检查标出的字段。'
      } else {
        saveError.value = message
      }
    }
  } finally {
    if (saveRequest.finish(controller)) saving.value = false
  }
}

onMounted(loadConfiguration)
</script>
