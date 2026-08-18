<template>
  <section class="chat-tool-trace" aria-label="工具执行过程">
    <button
      type="button"
      class="chat-tool-trace-heading"
      :aria-label="`${traceExpanded ? '收起' : '展开'}工具执行过程`"
      :aria-expanded="traceExpanded"
      @click="traceExpanded = !traceExpanded"
    >
      <span>工具过程 · {{ tools.length }}</span>
      <span>{{ traceExpanded ? '收起' : '展开' }}</span>
    </button>
    <template v-if="traceExpanded">
      <article
        v-for="tool in tools"
        :key="tool.id"
        class="chat-tool-call"
        :class="`is-${tool.status}`"
        data-testid="tool-call"
      >
        <div class="chat-tool-summary">
          <div>
            <strong>{{ tool.label }}</strong>
            <p>{{ tool.argumentSummary }}</p>
          </div>
          <span>{{ statusLabel(tool.status) }}</span>
        </div>
        <p class="chat-tool-result">{{ tool.resultSummary }}</p>
        <button
          type="button"
          class="chat-tool-raw-toggle"
          :aria-label="`${rawExpanded.has(tool.id) ? '收起' : '展开'}${tool.label}的原始数据`"
          :aria-expanded="rawExpanded.has(tool.id)"
          @click="toggle(tool.id)"
        >
          {{ rawExpanded.has(tool.id) ? '收起原始数据' : '查看原始数据' }}
        </button>
        <pre v-if="rawExpanded.has(tool.id)" data-testid="tool-raw-data">{{ rawData(tool) }}</pre>
      </article>
    </template>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'

import type { ChatToolCall, ChatToolCallStatus } from '@/stores/chat'

defineProps<{ tools: ChatToolCall[] }>()

const traceExpanded = ref(true)
const rawExpanded = ref(new Set<string>())

function toggle(id: string) {
  const next = new Set(rawExpanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  rawExpanded.value = next
}

function statusLabel(status: ChatToolCallStatus) {
  if (status === 'running') return '执行中'
  if (status === 'failed') return '失败'
  return '完成'
}

function rawData(tool: ChatToolCall) {
  return JSON.stringify({
    arguments: tool.arguments,
    ...(tool.result ? { result: tool.result } : {}),
  }, null, 2)
}
</script>
