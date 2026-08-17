<template>
  <section class="foundation-placeholder" aria-labelledby="capability-heading">
    <n-icon :component="content.icon" aria-hidden="true" />
    <div>
      <h2 id="capability-heading">{{ content.title }}</h2>
      <p>{{ content.description }}</p>
      <div
        v-if="isChat && chatProviderStatus.state === 'missing'"
        class="capability-recovery"
        data-testid="chat-provider-missing"
        role="status"
      >
        <p>
          对话 Provider 尚缺少：
          {{ chatProviderStatus.fields.map((field) => CHAT_PROVIDER_FIELD_LABELS[field]).join('、') }}。
        </p>
        <router-link
          class="capability-action"
          data-testid="configure-chat-provider"
          :to="{ name: 'Settings', hash: '#chat-provider-settings' }"
        >
          配置对话 Provider
        </router-link>
      </div>
      <div
        v-else-if="isChat && chatProviderStatus.state === 'invalid'"
        class="capability-recovery"
        role="alert"
      >
        <p>对话 Provider 配置无效，请检查对应字段。</p>
        <router-link class="capability-action" :to="{ name: 'Settings', hash: '#chat-provider-settings' }">
          检查对话 Provider
        </router-link>
      </div>
      <p v-else-if="isChat && chatProviderStatus.state === 'error'" role="alert">
        {{ chatProviderStatus.message }}
      </p>
    </div>
    <n-tag size="small" :bordered="false">
      {{ statusLabel }}
    </n-tag>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { ChatbubbleEllipsesOutline, SearchOutline } from '@vicons/ionicons5'

import { useChatProviderStatus } from '@/composables/useChatProviderStatus'
import { CHAT_PROVIDER_FIELD_LABELS } from '@/utils/chatProviderSettings'

const route = useRoute()
const isChat = computed(() => route.meta.capability === 'chat')
const { status: chatProviderStatus, loadStatus } = useChatProviderStatus()
const CHAT_STATUS_LABELS: Record<typeof chatProviderStatus.value.state, string> = {
  idle: '正在检查配置',
  loading: '正在检查配置',
  ready: '配置已就绪',
  missing: '需要配置',
  invalid: '需要配置',
  error: '配置状态未知',
}
const content = computed(() => route.meta.capability === 'chat'
  ? {
      icon: ChatbubbleEllipsesOutline,
      title: '对话工作区将在后续工单接入',
      description: '产品外壳已为 Agent 对话保留稳定路由和导航位置。',
    }
  : {
      icon: SearchOutline,
      title: '知识库检索将在后续工单接入',
      description: '产品外壳已为素材检索和脚本匹配保留稳定入口。',
    })
const statusLabel = computed(() => {
  if (!isChat.value) return '入口已就绪'
  return CHAT_STATUS_LABELS[chatProviderStatus.value.state]
})

onMounted(() => {
  if (isChat.value) void loadStatus()
})
</script>

<style scoped>
.foundation-placeholder {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 16px;
  min-height: 128px;
  padding: 24px;
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-surface);
  background: var(--color-surface-primary);
}
.foundation-placeholder > .n-icon { color: var(--color-accent-strong); font-size: 28px; }
.foundation-placeholder h2 { margin: 0 0 8px; font-size: 18px; }
.foundation-placeholder p { margin: 0; color: var(--color-text-muted); line-height: 1.6; }
.capability-recovery { display: grid; justify-items: start; gap: 8px; margin-top: 16px; }
.capability-action { min-height: 40px; display: inline-flex; align-items: center; color: var(--color-accent-strong); font-weight: 700; }
@media (max-width: 640px) {
  .foundation-placeholder { grid-template-columns: auto minmax(0, 1fr); }
  .foundation-placeholder .n-tag { grid-column: 2; justify-self: start; }
}
</style>
