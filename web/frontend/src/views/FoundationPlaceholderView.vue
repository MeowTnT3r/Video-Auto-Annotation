<template>
  <section class="foundation-placeholder" aria-labelledby="capability-heading">
    <n-icon :component="content.icon" aria-hidden="true" />
    <div>
      <h2 id="capability-heading">{{ content.title }}</h2>
      <p>{{ content.description }}</p>
    </div>
    <n-tag size="small" :bordered="false">入口已就绪</n-tag>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { ChatbubbleEllipsesOutline, SearchOutline } from '@vicons/ionicons5'

const route = useRoute()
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
@media (max-width: 640px) {
  .foundation-placeholder { grid-template-columns: auto minmax(0, 1fr); }
  .foundation-placeholder .n-tag { grid-column: 2; justify-self: start; }
}
</style>
