<template>
  <div class="settings-page">
    <VisionProviderSettingsPanel />
    <EmbeddingKnowledgeSettingsPanel />
    <ProcessingSettingsPanel />
  </div>
</template>

<script setup lang="ts">
import EmbeddingKnowledgeSettingsPanel from '@/components/EmbeddingKnowledgeSettingsPanel.vue'
import ProcessingSettingsPanel from '@/components/ProcessingSettingsPanel.vue'
import VisionProviderSettingsPanel from '@/components/VisionProviderSettingsPanel.vue'
</script>
