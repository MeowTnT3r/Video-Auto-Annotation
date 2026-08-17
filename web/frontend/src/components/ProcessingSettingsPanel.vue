<template>
  <section v-if="hasSettings" class="processing-settings" aria-labelledby="processing-settings-heading">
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
</template>

<script setup lang="ts">
import { useProcessingSettings } from '@/composables/useProcessingSettings'

const {
  hasSettings,
  maxWorkers,
  savingWorkers,
  workerFeedback,
  saveMaxWorkers,
} = useProcessingSettings()
</script>
