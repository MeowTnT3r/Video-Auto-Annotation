<template>
  <div class="settings-page">
    <VisionProviderSettingsPanel />
    <ChatProviderSettingsPanel />
    <ProcessingSettingsPanel />
  </div>
</template>

<script setup lang="ts">
import ChatProviderSettingsPanel from '@/components/ChatProviderSettingsPanel.vue'
import ProcessingSettingsPanel from '@/components/ProcessingSettingsPanel.vue'
import VisionProviderSettingsPanel from '@/components/VisionProviderSettingsPanel.vue'
</script>
