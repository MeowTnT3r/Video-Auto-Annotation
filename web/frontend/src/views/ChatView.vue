<template>
  <section class="chat-view" aria-labelledby="chat-workspace-heading">
    <header class="chat-introduction">
      <div>
        <p class="section-kicker">自然语言工作区</p>
        <h2 id="chat-workspace-heading">与素材 Agent 对话</h2>
        <p>询问任务、标注记录与知识库内容，回答会在生成过程中持续显示。</p>
      </div>
      <span v-if="providerStatus.state === 'ready'" class="chat-ready-status">Provider 已就绪</span>
    </header>

    <div v-if="providerStatus.state === 'idle' || providerStatus.state === 'loading'" class="chat-state-panel" role="status">
      正在检查对话 Provider 配置
    </div>

    <div
      v-else-if="providerStatus.state === 'missing'"
      class="chat-state-panel is-recovery"
      data-testid="chat-provider-missing"
      role="status"
    >
      <strong>需要先完成对话 Provider 配置</strong>
      <p>尚缺少：{{ missingProviderFields }}。</p>
      <router-link
        class="chat-recovery-action"
        data-testid="configure-chat-provider"
        :to="{ name: 'Settings', hash: '#chat-provider-settings' }"
      >
        前往设置
      </router-link>
    </div>

    <div v-else-if="providerStatus.state === 'invalid'" class="chat-state-panel is-recovery" role="alert">
      <strong>对话 Provider 配置无效</strong>
      <p>请检查服务地址、模型和超时设置。</p>
      <router-link class="chat-recovery-action" :to="{ name: 'Settings', hash: '#chat-provider-settings' }">
        检查设置
      </router-link>
    </div>

    <div v-else-if="providerStatus.state === 'error'" class="chat-state-panel" role="alert">
      {{ providerStatus.message }}
    </div>

    <div v-else class="chat-workspace">
      <div class="chat-transcript" aria-live="polite" aria-label="对话记录">
        <div v-if="chat.messages.length === 0" class="chat-empty-state">
          <strong>开始一轮对话</strong>
          <p>可以询问任务进度、素材内容或知识库中的标注记录。</p>
        </div>

        <article
          v-for="message in chat.messages"
          :key="message.id"
          class="chat-message"
          :class="`is-${message.role}`"
          :data-testid="message.role === 'assistant' ? 'assistant-message' : 'user-message'"
        >
          <span class="chat-message-role">{{ message.role === 'user' ? '你' : 'Agent' }}</span>
          <ChatToolTrace
            v-if="message.role === 'assistant' && message.toolCalls.length"
            :tools="message.toolCalls"
          />
          <p v-if="message.role === 'user'" class="chat-user-copy">{{ message.text }}</p>
          <SafeMarkdown v-else-if="message.text" :source="message.text" />
          <p v-else-if="message.status === 'streaming'" class="chat-generating-copy">正在生成回答</p>
          <p v-else-if="message.status === 'complete'" class="chat-empty-answer">本轮没有返回正文。</p>
          <p v-else class="chat-empty-answer">未收到可显示的回答。</p>
          <p v-if="message.status === 'incomplete'" class="chat-message-warning">
            {{ message.error || '本轮回答未完整结束。' }}
          </p>
          <p v-if="message.status === 'cancelled'" class="chat-message-stopped">
            已停止，已保留生成内容。
          </p>
          <div v-if="message.status === 'incomplete'" class="chat-message-recovery">
            <strong data-testid="chat-error-kind">{{ chat.failureLabel(message.errorKind) }}</strong>
            <router-link
              v-if="message.errorKind === 'model_unavailable'"
              class="chat-recovery-action"
              :to="{ name: 'Settings', hash: '#chat-provider-settings' }"
            >
              检查对话 Provider 设置
            </router-link>
            <button
              v-else-if="chat.canRetry(message)"
              type="button"
              class="chat-retry-button"
              data-testid="chat-retry"
              @click="chat.retry(message.runId)"
            >
              重试本轮
            </button>
          </div>
        </article>
      </div>

      <p v-if="chat.visibleError" class="chat-run-error" role="alert">{{ chat.visibleError }}</p>
      <p v-else-if="chat.visibleNotice" class="chat-run-notice" role="status">{{ chat.visibleNotice }}</p>

      <form class="chat-composer" aria-label="发送消息" @submit.prevent="submitMessage">
        <label for="chat-message-input">消息</label>
        <textarea
          id="chat-message-input"
          v-model="draft"
          aria-label="发送给对话 Agent 的消息"
          rows="3"
          placeholder="输入问题，Enter 发送，Shift + Enter 换行"
          @compositionstart="isComposing = true"
          @compositionend="isComposing = false"
          @keydown="handleKeydown"
        />
        <div class="chat-composer-footer">
          <span>{{ chat.isRunning ? '正在接收回答' : '当前会话内会延续上下文' }}</span>
          <div class="chat-composer-actions">
            <button
              v-if="chat.isRunning"
              type="button"
              class="chat-stop-button"
              data-testid="chat-stop"
              :disabled="!chat.canStop"
              @click="chat.cancelActive"
            >
              {{ chat.isStopping ? '正在停止' : '停止回答' }}
            </button>
            <button
              type="submit"
              class="chat-send-button"
              data-testid="chat-send"
              :disabled="chat.isRunning || !draft.trim()"
            >
              {{ chat.isRunning ? '生成中' : '发送' }}
            </button>
          </div>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import SafeMarkdown from '@/components/SafeMarkdown.vue'
import ChatToolTrace from '@/components/ChatToolTrace.vue'
import { useChatProviderStatus } from '@/composables/useChatProviderStatus'
import { useChatStore } from '@/stores/chat'
import { CHAT_PROVIDER_FIELD_LABELS } from '@/utils/chatProviderSettings'

const chat = useChatStore()
const draft = ref('')
const isComposing = ref(false)
const { status: providerStatus, loadStatus } = useChatProviderStatus()

const missingProviderFields = computed(() => providerStatus.value.state === 'missing'
  ? providerStatus.value.fields.map((field) => CHAT_PROVIDER_FIELD_LABELS[field]).join('、')
  : '')

async function submitMessage() {
  const source = draft.value
  if (!source.trim() || chat.isRunning) return
  draft.value = ''
  await chat.send(source)
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || isComposing.value) return
  event.preventDefault()
  void submitMessage()
}

onMounted(() => {
  void loadStatus()
})
</script>

<style src="@/styles/chat.css"></style>
