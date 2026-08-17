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
          :disabled="loading"
          @click="loadConfiguration"
        >
          <n-icon :component="RefreshOutline" aria-hidden="true" />
          {{ loading ? '正在加载' : '重新加载' }}
        </button>
        <button
          type="button"
          class="primary-action"
          data-testid="save-provider-settings"
          :disabled="loading || saving || !hasLoadedConfiguration"
          @click="saveConfiguration"
        >
          {{ saving ? '正在保存' : '保存 Provider 设置' }}
        </button>
      </div>
    </header>

    <n-spin :show="loading">
      <div
        v-if="loading && !hasLoadedConfiguration"
        class="settings-loading-skeleton"
        data-testid="provider-loading-skeleton"
        aria-label="正在加载 Provider 设置"
        role="status"
      >
        <div class="skeleton-routing">
          <span class="skeleton-line is-title" />
          <span class="skeleton-line is-control" />
          <span class="skeleton-line is-row" />
          <span class="skeleton-line is-row" />
        </div>
        <div class="skeleton-preset-grid">
          <div class="skeleton-preset">
            <span class="skeleton-line is-title" />
            <span class="skeleton-line is-field" />
            <span class="skeleton-line is-field" />
          </div>
          <div class="skeleton-preset">
            <span class="skeleton-line is-title" />
            <span class="skeleton-line is-field" />
            <span class="skeleton-line is-field" />
          </div>
        </div>
      </div>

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
        <div v-if="isDirty" class="settings-feedback is-warning" role="status">
          保存 Provider 设置后可测试当前配置。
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
                  :disabled="testingProviders.has(preset) || !preset.name.trim() || isDirty"
                  @click="testPreset(preset)"
                >
                  <n-icon :component="PulseOutline" aria-hidden="true" />
                  {{ testingProviders.has(preset) ? '正在测试' : '测试连接' }}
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
              v-if="diagnostics.get(preset)"
              class="provider-diagnostic"
              :class="`is-${diagnostics.get(preset)?.state}`"
              :data-testid="`provider-diagnostic-${index}`"
              :role="diagnostics.get(preset)?.state === 'success' ? 'status' : 'alert'"
            >
              {{ diagnostics.get(preset)?.message }}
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

      <section v-if="hasLoadedConfiguration" class="processing-settings" aria-labelledby="processing-settings-heading">
        <div>
          <p class="settings-eyebrow">任务执行</p>
          <h3 id="processing-settings-heading">处理配置</h3>
          <p>限制单个任务同时处理的视频数量。</p>
        </div>
        <label class="field-control">
          <span>最大并发数</span>
          <input v-model.number="maxWorkers" name="max_workers" type="number" min="1" max="10" />
        </label>
        <button
          type="button"
          class="secondary-action"
          data-testid="save-max-workers"
          :disabled="savingWorkers"
          @click="saveMaxWorkers"
        >
          {{ savingWorkers ? '正在保存' : '保存并发设置' }}
        </button>
        <div
          v-if="workerFeedback"
          class="settings-feedback"
          :class="workerFeedback.state === 'success' ? 'is-success' : 'is-error'"
          :role="workerFeedback.state === 'success' ? 'status' : 'alert'"
        >
          {{ workerFeedback.message }}
        </div>
      </section>
    </n-spin>
  </section>
</template>

<script setup lang="ts">
import { onMounted } from 'vue'
import {
  AddOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseOutline,
  PulseOutline,
  RefreshOutline,
  TrashOutline,
} from '@vicons/ionicons5'

import { useVisionProviderSettings } from '@/composables/useVisionProviderSettings'

const {
  presets,
  currentProvider,
  fallbackChain,
  maxWorkers,
  hasLoadedConfiguration,
  loading,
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
} = useVisionProviderSettings()

onMounted(loadConfiguration)
</script>

<style src="@/styles/settings.css"></style>
