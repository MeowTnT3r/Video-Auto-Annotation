import type { Setting } from '@/types'

export const CHAT_PROVIDER_KEYS = {
  baseUrl: 'chat_base_url',
  model: 'chat_model',
  apiKey: 'chat_api_key',
  timeoutSeconds: 'chat_timeout_seconds',
} as const

export const CHAT_PROVIDER_FIELD_LABELS: Record<keyof typeof CHAT_PROVIDER_KEYS, string> = {
  baseUrl: '服务地址',
  model: '模型',
  apiKey: 'API Key',
  timeoutSeconds: '超时',
}

export type ChatProviderField = keyof typeof CHAT_PROVIDER_KEYS

export interface ChatProviderConfiguration {
  baseUrl: string
  model: string
  apiKey: ChatProviderApiKey
  timeoutSeconds: string
}

export type ChatProviderApiKey =
  | Readonly<{ state: 'missing'; value: '' }>
  | Readonly<{ state: 'saved'; value: string }>
  | Readonly<{ state: 'replacement'; value: string }>

export type ChatProviderFieldErrors = Partial<Record<ChatProviderField, string>>

export type ChatProviderReadiness =
  | { state: 'ready' }
  | { state: 'missing'; fields: ChatProviderField[] }
  | { state: 'invalid'; errors: ChatProviderFieldErrors }

function settingValue(settings: readonly Setting[], key: string): string {
  return settings.find((setting) => setting.key === key)?.value ?? ''
}

export function readChatProviderConfiguration(
  settings: readonly Setting[],
): ChatProviderConfiguration {
  const apiKey = settingValue(settings, CHAT_PROVIDER_KEYS.apiKey)
  return {
    baseUrl: settingValue(settings, CHAT_PROVIDER_KEYS.baseUrl),
    model: settingValue(settings, CHAT_PROVIDER_KEYS.model),
    apiKey: apiKey
      ? { state: 'saved', value: apiKey }
      : { state: 'missing', value: '' },
    timeoutSeconds: settingValue(settings, CHAT_PROVIDER_KEYS.timeoutSeconds) || '60',
  }
}

export function validateChatProviderConfiguration(
  configuration: ChatProviderConfiguration,
): ChatProviderFieldErrors {
  const errors: ChatProviderFieldErrors = {}
  const baseUrl = configuration.baseUrl.trim()
  if (!baseUrl) {
    errors.baseUrl = '服务地址不能为空。'
  } else {
    try {
      const parsed = new URL(baseUrl)
      if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname) {
        errors.baseUrl = '服务地址必须是有效的 HTTP 或 HTTPS 地址。'
      }
    } catch {
      errors.baseUrl = '服务地址必须是有效的 HTTP 或 HTTPS 地址。'
    }
  }
  if (!configuration.model.trim()) errors.model = '模型不能为空。'
  if (!configuration.apiKey.value.trim()) errors.apiKey = 'API Key 不能为空。'
  const timeout = Number(configuration.timeoutSeconds)
  if (!Number.isFinite(timeout) || timeout <= 0) {
    errors.timeoutSeconds = '超时必须是大于 0 的秒数。'
  }
  return errors
}

export function assessChatProviderConfiguration(
  settings: readonly Setting[],
): ChatProviderReadiness {
  const configuration = readChatProviderConfiguration(settings)
  const missing: ChatProviderField[] = []
  if (!configuration.baseUrl.trim()) missing.push('baseUrl')
  if (!configuration.model.trim()) missing.push('model')
  if (configuration.apiKey.state === 'missing') missing.push('apiKey')
  if (missing.length > 0) return { state: 'missing', fields: missing }
  const errors = validateChatProviderConfiguration(configuration)
  return Object.keys(errors).length > 0
    ? { state: 'invalid', errors }
    : { state: 'ready' }
}

export function redactChatProviderFeedback(message: string, apiKey: string): string {
  let redacted = message
  if (apiKey) redacted = redacted.replaceAll(apiKey, '***')
  return redacted
    .replace(/(api[_ -]?key(?:\s+(?:provided|is))?\s*[:=]\s*)[^\s,;]+/giu, '$1***')
    .replace(/(authorization\s*[:=]\s*bearer\s+)[^\s,;]+/giu, '$1***')
    .replace(/(bearer\s+)[A-Za-z0-9._~+/=-]+/giu, '$1***')
}

export function chatProviderFieldForError(message: string): ChatProviderField | null {
  const entry = Object.entries(CHAT_PROVIDER_KEYS)
    .find(([, settingKey]) => message.includes(settingKey))
  return entry ? entry[0] as ChatProviderField : null
}
