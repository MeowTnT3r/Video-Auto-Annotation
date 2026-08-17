<template>
  <section class="embedding-settings" aria-labelledby="embedding-settings-heading">
    <div>
      <p class="settings-eyebrow">知识库</p>
      <h3 id="embedding-settings-heading">嵌入模型</h3>
      <p>配置标注记录入库时使用的文本嵌入模型。</p>
    </div>
    <div
      v-if="!hasLoadedModel"
      class="settings-feedback"
      :class="settingsLoading ? 'is-warning' : 'is-error'"
      data-testid="embedding-settings-unavailable"
      :role="settingsLoading ? 'status' : 'alert'"
    >
      <strong>{{ settingsLoading ? '正在加载嵌入模型配置' : '嵌入模型配置尚未加载' }}</strong>
      <span>{{ settingsLoading ? '权威配置返回后即可编辑。' : '请使用上方的重新加载入口获取权威配置后再操作。' }}</span>
    </div>
    <label class="field-control">
      <span>当前嵌入模型</span>
      <input
        v-model="model"
        name="embedding_model"
        autocomplete="off"
        :disabled="!hasLoadedModel || savingModel || reingesting"
      />
    </label>
    <button
      type="button"
      class="secondary-action"
      data-testid="save-embedding-model"
      :disabled="!hasLoadedModel || savingModel || reingesting"
      @click="saveModel"
    >
      {{ savingModel ? '正在保存' : '保存嵌入模型' }}
    </button>
    <div
      v-if="modelChanged"
      class="settings-feedback is-warning"
      data-testid="embedding-model-change-warning"
      role="status"
    >
      <strong>保存前请确认重新入库影响</strong>
      <span>保存此变更后，知识库仍使用旧模型生成的嵌入，需要另行执行批量重新入库。</span>
    </div>
    <div
      v-if="feedback"
      class="settings-feedback"
      :class="feedback.state === 'success' ? 'is-success' : 'is-error'"
      :role="feedback.state === 'success' ? 'status' : 'alert'"
    >
      {{ feedback.message }}
    </div>
    <div
      v-if="reingestRequired"
      class="settings-feedback is-warning"
      data-testid="embedding-reingest-required"
      role="status"
    >
      <strong>知识库需要批量重新入库</strong>
      <span>知识库仍使用旧模型生成的嵌入。请在确认业务空闲后单独执行批量重新入库。</span>
    </div>
    <div class="bulk-reingest-actions">
      <button
        type="button"
        class="secondary-action"
        data-testid="request-bulk-reingest"
        :disabled="!hasLoadedModel || savingModel || reingesting"
        @click="confirmingReingest = true"
      >
        {{ reingesting ? '正在批量重新入库' : '批量重新入库' }}
      </button>
    </div>
    <div
      v-if="confirmingReingest"
      class="settings-feedback is-warning bulk-reingest-confirmation"
      data-testid="bulk-reingest-confirmation"
      role="alert"
      aria-labelledby="bulk-reingest-confirmation-heading"
    >
      <strong id="bulk-reingest-confirmation-heading">确认批量重新入库？</strong>
      <span>此操作会清空现有知识库索引，并重新处理全部标注记录，可能耗时较长。请保持服务运行直到汇总返回。</span>
      <div class="confirmation-actions">
        <button
          type="button"
          class="secondary-action"
          data-testid="cancel-bulk-reingest"
          :disabled="reingesting"
          @click="confirmingReingest = false"
        >
          取消
        </button>
        <button
          type="button"
          class="primary-action"
          data-testid="confirm-bulk-reingest"
          :disabled="reingesting"
          @click="runBulkReingest"
        >
          {{ reingesting ? '正在批量重新入库' : '确认重新入库' }}
        </button>
      </div>
    </div>
    <div v-if="reingesting" class="settings-feedback is-warning" role="status" aria-live="polite">
      <strong>正在批量重新入库</strong>
      <span>服务端正在对知识库执行批量重新入库，请勿重复启动。完成后将在此显示处理汇总。</span>
    </div>
    <div
      v-if="reingestError"
      class="settings-feedback is-error"
      data-testid="bulk-reingest-error"
      role="alert"
    >
      <strong>批量重新入库失败</strong>
      <span>{{ reingestError }}</span>
    </div>
    <div
      v-if="reingestSummary"
      class="settings-feedback bulk-reingest-summary"
      :class="reingestSummary.failed > 0 ? 'is-warning' : 'is-success'"
      data-testid="bulk-reingest-summary"
      role="status"
    >
      <strong>
        {{ reingestSummary.failed > 0
          ? `批量重新入库完成，但有 ${reingestSummary.failed} 条失败`
          : '批量重新入库完成' }}
      </strong>
      <dl>
        <div><dt>总计</dt><dd>{{ reingestSummary.total }}</dd></div>
        <div><dt>已入库</dt><dd>{{ reingestSummary.indexed }}</dd></div>
        <div><dt>已跳过</dt><dd>{{ reingestSummary.skipped }}</dd></div>
        <div><dt>失败</dt><dd>{{ reingestSummary.failed }}</dd></div>
      </dl>
      <ul v-if="reingestSummary.failures?.length" class="bulk-reingest-failures" aria-label="重新入库失败明细">
        <li
          v-for="failure in reingestSummary.failures"
          :key="failure.annotation_id"
          :data-testid="`bulk-reingest-failure-${failure.annotation_id}`"
        >
          <strong>{{ failure.file_name || `标注记录 #${failure.annotation_id}` }}</strong>
          <span>{{ failure.reason }}</span>
        </li>
      </ul>
      <p v-else-if="reingestSummary.failed > 0">服务端未返回失败明细，请检查后端日志后重试。</p>
    </div>
  </section>
</template>

<script setup lang="ts">
import { useEmbeddingKnowledgeSettings } from '@/composables/useEmbeddingKnowledgeSettings'

const {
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
} = useEmbeddingKnowledgeSettings()
</script>
