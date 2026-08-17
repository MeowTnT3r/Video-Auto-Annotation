import type { ProviderCapabilities, ProviderPreset, Setting } from '@/types'

export interface VisionProviderConfiguration {
  presets: ProviderPreset[]
  currentProvider: string
  fallbackChain: string[]
}

const DEFAULT_MAX_IMAGES = 10
const DEFAULT_MAX_PAYLOAD_BYTES = 10 * 1024 * 1024

function settingValue(settings: readonly Setting[], key: string): string {
  return settings.find((setting) => setting.key === key)?.value ?? ''
}

function normalizeCapabilities(value: unknown): ProviderCapabilities {
  const source = value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
  return {
    ...source,
    supports_image_base64: source.supports_image_base64 === true,
    supports_image_url: source.supports_image_url === true,
    supports_video_url: source.supports_video_url === true,
    max_images: typeof source.max_images === 'number' ? source.max_images : DEFAULT_MAX_IMAGES,
    max_payload_bytes: typeof source.max_payload_bytes === 'number'
      ? source.max_payload_bytes
      : DEFAULT_MAX_PAYLOAD_BYTES,
  }
}

function parsePresets(value: string): ProviderPreset[] {
  const parsed: unknown = JSON.parse(value || '[]')
  if (!Array.isArray(parsed)) throw new Error('Provider 预置不是有效列表。')
  return parsed.map((item) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      throw new Error('Provider 预置中包含无效项目。')
    }
    const source = item as Record<string, unknown>
    return {
      ...source,
      name: typeof source.name === 'string' ? source.name : '',
      type: typeof source.type === 'string' ? source.type : '',
      base_url: typeof source.base_url === 'string' ? source.base_url : '',
      model: typeof source.model === 'string' ? source.model : '',
      api_key: typeof source.api_key === 'string' ? source.api_key : '',
      capabilities: normalizeCapabilities(source.capabilities),
    }
  })
}

function parseFallbackChain(value: string): string[] {
  const parsed: unknown = JSON.parse(value || '[]')
  if (!Array.isArray(parsed) || parsed.some((name) => typeof name !== 'string')) {
    throw new Error('降级链不是有效列表。')
  }
  return parsed
}

export function readVisionProviderConfiguration(
  settings: readonly Setting[],
): VisionProviderConfiguration {
  return {
    presets: parsePresets(settingValue(settings, 'provider_presets')),
    currentProvider: settingValue(settings, 'provider_current'),
    fallbackChain: parseFallbackChain(settingValue(settings, 'provider_fallback_chain')),
  }
}

export function readMaxWorkers(settings: readonly Setting[]): number {
  const parsed = Number.parseInt(settingValue(settings, 'max_workers'), 10)
  return Number.isInteger(parsed) && parsed >= 1 && parsed <= 10 ? parsed : 5
}

export function createProviderPreset(): ProviderPreset {
  return {
    name: '',
    type: 'openai_compatible',
    base_url: '',
    model: '',
    api_key: '',
    capabilities: normalizeCapabilities(undefined),
  }
}

export function serializeVisionProviderConfiguration(
  configuration: VisionProviderConfiguration,
): string {
  return JSON.stringify(configuration)
}

export function validateVisionProviderConfiguration(
  configuration: VisionProviderConfiguration,
): string[] {
  const errors: string[] = []
  const { presets, currentProvider, fallbackChain } = configuration
  if (presets.length === 0) errors.push('至少需要一个 Provider 预置。')

  const names = presets.map((preset) => preset.name.trim()).filter(Boolean)
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const name of names) {
    if (seen.has(name)) duplicates.add(name)
    seen.add(name)
  }
  if (duplicates.size) errors.push(`预置名称不能重复：${Array.from(duplicates).join('、')}。`)

  presets.forEach((preset, index) => {
    const position = `预置 ${index + 1}`
    if (!preset.name.trim()) errors.push(`${position}缺少名称。`)
    if (!preset.type.trim()) errors.push(`${position}缺少类型。`)
    if (!preset.base_url.trim()) errors.push(`${position}缺少端点。`)
    else {
      try {
        const endpoint = new URL(preset.base_url)
        if (!['http:', 'https:'].includes(endpoint.protocol) || !endpoint.hostname) {
          errors.push(`${position}的端点必须是有效的 HTTP 或 HTTPS 地址。`)
        }
      } catch {
        errors.push(`${position}的端点必须是有效的 HTTP 或 HTTPS 地址。`)
      }
    }
    if (!preset.model.trim()) errors.push(`${position}缺少模型。`)
    if (!Number.isInteger(preset.capabilities.max_images) || preset.capabilities.max_images < 0) {
      errors.push(`${position}的最多图片数必须是非负整数。`)
    }
    if (!Number.isInteger(preset.capabilities.max_payload_bytes) || preset.capabilities.max_payload_bytes < 0) {
      errors.push(`${position}的载荷上限必须是非负整数。`)
    }
  })

  const knownNames = new Set(names)
  if (!currentProvider) errors.push('请选择当前 Provider。')
  else if (!knownNames.has(currentProvider)) {
    errors.push(`当前 Provider 引用了不存在的预置：${currentProvider}。`)
  }

  const invalidFallbacks = Array.from(new Set(
    fallbackChain.filter((name) => !knownNames.has(name)),
  ))
  if (invalidFallbacks.length) {
    errors.push(`降级链引用了不存在的预置：${invalidFallbacks.join('、')}。`)
  }
  if (new Set(fallbackChain).size !== fallbackChain.length) {
    errors.push('降级链不能包含重复预置。')
  }
  return errors
}

export function isMaskedSecret(value: string): boolean {
  return value.length > 0 && (
    value.split('').every((character) => character === '*' || character === '•')
    || /^.{3}\*{3,}.{3}$/u.test(value)
  )
}

export function maskPlaintextSecrets(presets: ProviderPreset[]): void {
  for (const preset of presets) {
    if (preset.api_key && !isMaskedSecret(preset.api_key)) preset.api_key = '***'
  }
}

export function readableProviderError(
  error: unknown,
  fallback: string,
  presets: readonly ProviderPreset[],
): string {
  let detail = fallback
  if (error && typeof error === 'object' && 'response' in error) {
    const response = (error as { response?: { data?: { detail?: unknown } } }).response
    if (typeof response?.data?.detail === 'string') detail = response.data.detail
  } else if (error instanceof Error && error.message) {
    detail = error.message
  }
  return redactProviderFeedback(detail, presets)
}

export function redactProviderFeedback(
  message: string,
  presets: readonly ProviderPreset[],
): string {
  let redacted = message
  for (const preset of presets) {
    if (preset.api_key && !isMaskedSecret(preset.api_key)) {
      redacted = redacted.replaceAll(preset.api_key, '***')
    }
  }
  return redacted
    .replace(/(api[_ -]?key\s*[:=]\s*)[^\s,;]+/giu, '$1***')
    .replace(/(authorization\s*[:=]\s*bearer\s+)[^\s,;]+/giu, '$1***')
    .replace(/(bearer\s+)[A-Za-z0-9._~+/=-]+/giu, '$1***')
}

export function isCancelledRequest(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
    || Boolean(error && typeof error === 'object' && 'code' in error
      && (error as { code?: unknown }).code === 'ERR_CANCELED')
}
