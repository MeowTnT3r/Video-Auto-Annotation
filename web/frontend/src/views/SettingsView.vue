<template>
  <div class="settings-page">
    <VisionProviderSettingsPanel />
    <ProcessingSettingsPanel />
  </div>
</template>

<script setup lang="ts">
import ProcessingSettingsPanel from '@/components/ProcessingSettingsPanel.vue'
import VisionProviderSettingsPanel from '@/components/VisionProviderSettingsPanel.vue'
</script>
