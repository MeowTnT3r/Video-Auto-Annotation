<template>
  <section class="settings-page" aria-labelledby="vision-provider-heading">
    <header class="settings-intro">
      <div>
        <p class="settings-eyebrow">模型服务</p>
        <h2 id="vision-provider-heading">视觉分析 Provider</h2>
        <p>管理视频分析使用的服务预置、当前 Provider 与失败后的降级顺序。</p>
      </div>
      <div class="settings-primary-actions">
        <button
          type="button"
          class="secondary-action"
          data-testid="reload-provider-settings"
          :disabled="settingStore.loading"
          @click="loadConfiguration"
        >
          <n-icon :component="RefreshOutline" aria-hidden="true" />
          {{ settingStore.loading ? '正在加载' : '重新加载' }}
        </button>
        <button
          type="button"
          class="primary-action"
          data-testid="save-provider-settings"
          :disabled="settingStore.loading || saving || !hasLoadedConfiguration"
          @click="saveConfiguration"
        >
          {{ saving ? '正在保存' : '保存 Provider 设置' }}
        </button>
      </div>
    </header>

    <n-spin :show="settingStore.loading">
      <div v-if="loadError" class="settings-feedback is-error" data-testid="provider-load-error" role="alert">
        <strong>设置加载失败</strong>
        <span>{{ loadError }}</span>
        <button type="button" class="text-action" @click="loadConfiguration">重新加载</button>
      </div>

      <form v-if="hasLoadedConfiguration" class="provider-form" @submit.prevent="saveConfiguration">
        <div
          v-if="showValidation && validationErrors.length"
          class="settings-feedback is-error"
          data-testid="provider-validation"
          role="alert"
        >
          <strong>请先修正 Provider 配置</strong>
          <ul>
            <li v-for="error in validationErrors" :key="error">{{ error }}</li>
          </ul>
        </div>
        <div v-if="saveError" class="settings-feedback is-error" role="alert">
          <strong>Provider 设置保存失败</strong>
          <span>{{ saveError }}</span>
        </div>
        <div v-else-if="saveSuccess" class="settings-feedback is-success" role="status">
          {{ saveSuccess }}
        </div>
        <section class="provider-routing" aria-labelledby="provider-routing-heading">
          <div>
            <p class="settings-eyebrow">运行路由</p>
            <h3 id="provider-routing-heading">当前 Provider 与降级链</h3>
            <p>任务首先使用当前 Provider；失败后按列表顺序尝试其余预置。</p>
          </div>

          <label class="field-control routing-current">
            <span>当前 Provider</span>
            <select v-model="currentProvider" name="current-provider">
              <option value="">请选择预置</option>
              <option v-for="preset in presets" :key="preset.name" :value="preset.name">
                {{ preset.name || '未命名预置' }}
              </option>
            </select>
          </label>

          <ol class="fallback-chain" aria-label="降级链顺序">
            <li v-for="(name, index) in fallbackChain" :key="`${name}-${index}`">
              <span class="fallback-position">{{ index + 1 }}.</span>
              <strong>{{ name }}</strong>
              <span v-if="name === currentProvider" class="current-indicator">当前</span>
              <div class="fallback-actions">
                <button
                  type="button"
                  class="order-control"
                  :data-testid="`move-fallback-${index}-up`"
                  :aria-label="`将 ${name} 在降级链中上移`"
                  :disabled="index === 0"
                  @click="moveFallback(index, -1)"
                >
                  <n-icon :component="ChevronUpOutline" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  class="order-control"
                  :data-testid="`move-fallback-${index}-down`"
                  :aria-label="`将 ${name} 在降级链中下移`"
                  :disabled="index === fallbackChain.length - 1"
                  @click="moveFallback(index, 1)"
                >
                  <n-icon :component="ChevronDownOutline" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  class="order-control"
                  :data-testid="`remove-fallback-${index}`"
                  :aria-label="`从降级链移除 ${name}`"
                  @click="removeFallback(index)"
                >
                  <n-icon :component="CloseOutline" aria-hidden="true" />
                </button>
              </div>
            </li>
          </ol>
        </section>

        <section class="preset-section" aria-labelledby="provider-presets-heading">
          <div class="section-heading-row">
            <div>
              <p class="settings-eyebrow">结构化预置</p>
              <h3 id="provider-presets-heading">Provider 预置</h3>
            </div>
            <div class="section-heading-actions">
              <span>{{ presets.length }} 个预置</span>
              <button type="button" class="secondary-action" data-testid="add-provider-preset" @click="addPreset">
                <n-icon :component="AddOutline" aria-hidden="true" />
                新增预置
              </button>
            </div>
          </div>

          <div v-if="presets.length === 0" class="settings-empty" role="status">
            尚未配置视觉分析 Provider。
          </div>

          <article
            v-for="(preset, index) in presets"
            v-else
            :key="index"
            class="provider-preset"
            :aria-labelledby="`provider-preset-${index}`"
          >
            <header>
              <div>
                <span class="preset-index">预置 {{ index + 1 }}</span>
                <h4 :id="`provider-preset-${index}`">{{ preset.name || '未命名预置' }}</h4>
              </div>
              <div class="preset-actions">
                <span v-if="preset.name === currentProvider" class="current-indicator">当前 Provider</span>
                <button
                  v-if="!fallbackChain.includes(preset.name)"
                  type="button"
                  class="secondary-action"
                  :data-testid="`add-fallback-${index}`"
                  :disabled="!preset.name.trim()"
                  @click="addFallback(index)"
                >
                  加入降级链
                </button>
                <button
                  type="button"
                  class="secondary-action"
                  :data-testid="`test-provider-${index}`"
                  :disabled="testingProviders.has(index) || !preset.name.trim()"
                  @click="testPreset(index)"
                >
                  <n-icon :component="PulseOutline" aria-hidden="true" />
                  {{ testingProviders.has(index) ? '正在测试' : '测试连接' }}
                </button>
                <button
                  type="button"
                  class="danger-action"
                  :data-testid="`remove-provider-${index}`"
                  :aria-label="`移除 ${preset.name || `预置 ${index + 1}`}`"
                  @click="removePreset(index)"
                >
                  <n-icon :component="TrashOutline" aria-hidden="true" />
                </button>
              </div>
            </header>

            <div
              v-if="diagnostics[index]"
              class="provider-diagnostic"
              :class="`is-${diagnostics[index]?.state}`"
              :data-testid="`provider-diagnostic-${index}`"
              :role="diagnostics[index]?.state === 'success' ? 'status' : 'alert'"
            >
              {{ diagnostics[index]?.message }}
            </div>

            <div class="provider-fields">
              <label class="field-control">
                <span>名称</span>
                <input v-model="preset.name" :name="`presets.${index}.name`" autocomplete="off" />
              </label>
              <label class="field-control">
                <span>类型</span>
                <input v-model="preset.type" :name="`presets.${index}.type`" autocomplete="off" />
              </label>
              <label class="field-control is-wide">
                <span>端点</span>
                <input v-model="preset.base_url" :name="`presets.${index}.base_url`" inputmode="url" autocomplete="url" />
              </label>
              <label class="field-control">
                <span>模型</span>
                <input v-model="preset.model" :name="`presets.${index}.model`" autocomplete="off" />
              </label>
              <label class="field-control">
                <span>API Key</span>
                <input
                  v-model="preset.api_key"
                  :name="`presets.${index}.api_key`"
                  type="password"
                  autocomplete="new-password"
                  placeholder="留空则不配置密钥"
                />
                <small>掩码表示现有密钥未修改；输入新明文才会替换。</small>
              </label>
            </div>

            <fieldset class="capability-fields">
              <legend>输入能力</legend>
              <label>
                <input v-model="preset.capabilities.supports_image_base64" type="checkbox" :name="`presets.${index}.capabilities.supports_image_base64`" />
                图片 Base64
              </label>
              <label>
                <input v-model="preset.capabilities.supports_image_url" type="checkbox" :name="`presets.${index}.capabilities.supports_image_url`" />
                图片 URL
              </label>
              <label>
                <input v-model="preset.capabilities.supports_video_url" type="checkbox" :name="`presets.${index}.capabilities.supports_video_url`" />
                视频 URL
              </label>
              <label class="capability-number">
                <span>最多图片数</span>
                <input v-model.number="preset.capabilities.max_images" type="number" min="0" :name="`presets.${index}.capabilities.max_images`" />
              </label>
              <label class="capability-number">
                <span>载荷上限（字节）</span>
                <input v-model.number="preset.capabilities.max_payload_bytes" type="number" min="0" :name="`presets.${index}.capabilities.max_payload_bytes`" />
              </label>
            </fieldset>
          </article>
        </section>
      </form>
    </n-spin>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { AddOutline, ChevronDownOutline, ChevronUpOutline, CloseOutline, PulseOutline, RefreshOutline, TrashOutline } from '@vicons/ionicons5'

import { useSettingStore } from '@/stores/setting'
import type { ProviderCapabilities, ProviderPreset } from '@/types'

const settingStore = useSettingStore()

const presets = ref<ProviderPreset[]>([])
const currentProvider = ref('')
const fallbackChain = ref<string[]>([])
const loadError = ref('')
const hasLoadedConfiguration = ref(false)
const saveError = ref('')
const saveSuccess = ref('')
const saving = ref(false)
const showValidation = ref(false)
const testingProviders = ref(new Set<number>())
const diagnostics = ref<Record<number, { state: 'success' | 'error'; message: string }>>({})

const validationErrors = computed(() => {
  const errors: string[] = []
  if (presets.value.length === 0) errors.push('至少需要一个 Provider 预置。')

  const names = presets.value.map((preset) => preset.name.trim()).filter(Boolean)
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const name of names) {
    if (seen.has(name)) duplicates.add(name)
    seen.add(name)
  }
  if (duplicates.size) errors.push(`预置名称不能重复：${Array.from(duplicates).join('、')}。`)

  presets.value.forEach((preset, index) => {
    const position = `预置 ${index + 1}`
    if (!preset.name.trim()) errors.push(`${position}缺少名称。`)
    if (!preset.type.trim()) errors.push(`${position}缺少类型。`)
    if (!preset.base_url.trim()) errors.push(`${position}缺少端点。`)
    if (!preset.model.trim()) errors.push(`${position}缺少模型。`)
    if (!Number.isInteger(preset.capabilities.max_images) || preset.capabilities.max_images < 0) {
      errors.push(`${position}的最多图片数必须是非负整数。`)
    }
    if (!Number.isInteger(preset.capabilities.max_payload_bytes) || preset.capabilities.max_payload_bytes < 0) {
      errors.push(`${position}的载荷上限必须是非负整数。`)
    }
  })

  const knownNames = new Set(names)
  if (!currentProvider.value) errors.push('请选择当前 Provider。')
  else if (!knownNames.has(currentProvider.value)) {
    errors.push(`当前 Provider 引用了不存在的预置：${currentProvider.value}。`)
  }

  const invalidFallbacks = Array.from(new Set(
    fallbackChain.value.filter((name) => !knownNames.has(name)),
  ))
  if (invalidFallbacks.length) {
    errors.push(`降级链引用了不存在的预置：${invalidFallbacks.join('、')}。`)
  }
  if (new Set(fallbackChain.value).size !== fallbackChain.value.length) {
    errors.push('降级链不能包含重复预置。')
  }
  return errors
})

function defaultCapabilities(value: unknown): ProviderCapabilities {
  const source = value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
  return {
    ...source,
    supports_image_base64: source.supports_image_base64 === true,
    supports_image_url: source.supports_image_url === true,
    supports_video_url: source.supports_video_url === true,
    max_images: typeof source.max_images === 'number' ? source.max_images : 10,
    max_payload_bytes: typeof source.max_payload_bytes === 'number' ? source.max_payload_bytes : 10 * 1024 * 1024,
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
      capabilities: defaultCapabilities(source.capabilities),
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

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message
  return '无法读取 Provider 设置，请稍后重试。'
}

function isMaskedSecret(value: string): boolean {
  return value.length > 0 && (value.split('').every((character) => character === '*' || character === '•')
    || /^.{3}\*{3,}.{3}$/u.test(value))
}

function safeSaveError(error: unknown): string {
  let detail = '无法保存 Provider 设置，请检查配置后重试。'
  if (error && typeof error === 'object' && 'response' in error) {
    const response = (error as { response?: { data?: { detail?: unknown } } }).response
    if (typeof response?.data?.detail === 'string') detail = response.data.detail
  } else if (error instanceof Error && error.message) {
    detail = error.message
  }
  for (const preset of presets.value) {
    if (preset.api_key && !isMaskedSecret(preset.api_key)) {
      detail = detail.replaceAll(preset.api_key, '***')
    }
  }
  return detail
}

function safeDiagnosticError(error: unknown): string {
  let detail = 'Provider 连通性测试失败，请检查端点、模型与密钥。'
  if (error && typeof error === 'object' && 'response' in error) {
    const response = (error as { response?: { data?: { detail?: unknown } } }).response
    if (typeof response?.data?.detail === 'string') detail = response.data.detail
  } else if (error instanceof Error && error.message) {
    detail = error.message
  }
  for (const preset of presets.value) {
    if (preset.api_key && !isMaskedSecret(preset.api_key)) {
      detail = detail.replaceAll(preset.api_key, '***')
    }
  }
  return detail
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
  presets.value.push({
    name: '',
    type: 'openai_compatible',
    base_url: '',
    model: '',
    api_key: '',
    capabilities: defaultCapabilities(undefined),
  })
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
  presets.value.splice(index, 1)
  fallbackChain.value = fallbackChain.value.filter((name) => name !== removed.name)
  if (currentProvider.value === removed.name) currentProvider.value = ''
  diagnostics.value = {}
  testingProviders.value = new Set()
  saveSuccess.value = ''
}

async function testPreset(index: number) {
  const preset = presets.value[index]
  if (!preset?.name.trim() || testingProviders.value.has(index)) return
  testingProviders.value = new Set(testingProviders.value).add(index)
  const nextDiagnostics = { ...diagnostics.value }
  delete nextDiagnostics[index]
  diagnostics.value = nextDiagnostics
  try {
    const result = await settingStore.testProvider(preset.name)
    diagnostics.value = {
      ...diagnostics.value,
      [index]: {
        state: result.success ? 'success' : 'error',
        message: result.message || (result.success ? 'Provider 连通性测试通过。' : 'Provider 连通性测试失败。'),
      },
    }
  } catch (error) {
    diagnostics.value = {
      ...diagnostics.value,
      [index]: { state: 'error', message: safeDiagnosticError(error) },
    }
  } finally {
    const next = new Set(testingProviders.value)
    next.delete(index)
    testingProviders.value = next
  }
}

async function loadConfiguration() {
  loadError.value = ''
  try {
    await settingStore.fetchSettings()
    const loadedPresets = parsePresets(settingStore.getValue('provider_presets'))
    const loadedCurrent = settingStore.getValue('provider_current')
    const loadedFallbackChain = parseFallbackChain(settingStore.getValue('provider_fallback_chain'))
    presets.value = loadedPresets
    currentProvider.value = loadedCurrent
    fallbackChain.value = loadedFallbackChain
    hasLoadedConfiguration.value = true
    saveError.value = ''
    saveSuccess.value = ''
    showValidation.value = false
    diagnostics.value = {}
  } catch (error) {
    loadError.value = errorMessage(error)
  }
}

async function saveConfiguration() {
  if (saving.value || settingStore.loading) return
  showValidation.value = true
  if (validationErrors.value.length) return
  saving.value = true
  saveError.value = ''
  saveSuccess.value = ''
  try {
    await settingStore.updateSetting('provider_presets', JSON.stringify(presets.value))
    await settingStore.updateSetting('provider_current', currentProvider.value)
    await settingStore.updateSetting('provider_fallback_chain', JSON.stringify(fallbackChain.value))
    for (const preset of presets.value) {
      if (preset.api_key && !isMaskedSecret(preset.api_key)) preset.api_key = '***'
    }
    saveSuccess.value = 'Provider 设置已保存。'
  } catch (error) {
    saveError.value = safeSaveError(error)
  } finally {
    saving.value = false
  }
}

onMounted(loadConfiguration)
</script>

<style src="@/styles/settings.css"></style>
