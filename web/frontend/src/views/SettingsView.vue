<template>
  <div class="settings-page">
    <VisionProviderSettingsPanel />
    <ChatProviderSettingsPanel />
    <EmbeddingKnowledgeSettingsPanel />
    <ProcessingSettingsPanel />
  </div>
</template>

<script setup lang="ts">
import ChatProviderSettingsPanel from '@/components/ChatProviderSettingsPanel.vue'
import EmbeddingKnowledgeSettingsPanel from '@/components/EmbeddingKnowledgeSettingsPanel.vue'
import ProcessingSettingsPanel from '@/components/ProcessingSettingsPanel.vue'
import VisionProviderSettingsPanel from '@/components/VisionProviderSettingsPanel.vue'
</script>
