<template>
  <section class="chat-view" aria-labelledby="chat-workspace-heading">
    <header class="chat-introduction">
      <div>
        <p class="section-kicker">自然语言工作区</p>
        <h2 id="chat-workspace-heading">与素材 Agent 对话</h2>
        <p>询问任务、标注记录与知识库内容，回答会在生成过程中持续显示。</p>
      </div>
      <div
        v-if="providerStatus.state !== 'idle' && providerStatus.state !== 'loading'"
        class="chat-header-actions"
      >
        <span v-if="providerStatus.state === 'ready'" class="chat-ready-status">Provider 已就绪</span>
        <button
          type="button"
          class="chat-secondary-button"
          data-testid="chat-new"
          @click="chat.newConversation()"
        >
          新建对话
        </button>
      </div>
    </header>

    <div
      v-if="chat.persistenceFailed"
      class="chat-state-panel is-recovery"
      data-testid="chat-persistence-alert"
      role="alert"
    >
      <strong>聊天记录保存失败</strong>
      <p>浏览器存储空间不足或不可用，当前对话仅保留在页面内存中，刷新后将丢失。请清理浏览器存储后重试。</p>
    </div>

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

    <div
      v-if="providerStatus.state !== 'idle' && providerStatus.state !== 'loading'"
      class="chat-workspace"
    >
      <aside class="chat-history-panel" aria-label="近期对话">
        <div class="chat-history-heading">
          <strong>近期对话</strong>
          <span>{{ chat.recentConversations.length }}</span>
        </div>
        <button
          type="button"
          class="chat-folder-create-toggle"
          data-testid="chat-new-folder"
          @click="showFolderForm = !showFolderForm"
        >
          + 新建项目文件夹
        </button>
        <form v-if="showFolderForm" class="chat-folder-form" @submit.prevent="createFolder">
          <input
            v-model="folderName"
            data-testid="chat-folder-name"
            aria-label="项目文件夹名称"
            maxlength="60"
            placeholder="文件夹名称"
          >
          <button type="submit" data-testid="chat-create-folder" :disabled="!folderName.trim()">创建</button>
        </form>
        <p v-if="chat.recentConversations.length === 0" class="chat-history-empty">
          发送消息后会保存在本机浏览器。
        </p>
        <div v-if="chat.recentConversations.length || chat.folders.length" class="chat-history-groups">
          <div class="chat-history-list" data-testid="chat-unfiled-conversations" @dragover.prevent @drop="dropIntoFolder()">
            <div
              v-for="conversation in chat.conversationsInFolder()"
              :key="conversation.id"
              class="chat-history-row"
            >
              <button
                type="button"
                class="chat-history-item"
                data-testid="chat-history-item"
                :aria-current="conversation.id === chat.currentConversationId ? 'true' : undefined"
                :data-running="chat.isConversationRunning(conversation.id) ? 'true' : undefined"
                draggable="true"
                @dragstart="startDragging(conversation.id)"
                @dragover.prevent.stop
                @drop.prevent.stop="dropBeforeConversation(conversation.id)"
                @click="chat.selectConversation(conversation.id)"
              >
                <span>{{ conversation.title }}</span>
                <small v-if="chat.isConversationRunning(conversation.id)">生成中</small>
              </button>
              <div v-if="pendingDeleteConversationId === conversation.id" class="chat-history-delete-confirmation">
                <button type="button" data-testid="chat-delete-confirm" @click="confirmDeleteConversation(conversation.id)">确认</button>
                <button type="button" data-testid="chat-delete-cancel" @click="pendingDeleteConversationId = undefined">取消</button>
              </div>
              <button
                v-else
                type="button"
                class="chat-history-delete"
                data-testid="chat-delete-conversation"
                :aria-label="`删除对话：${conversation.title}`"
                :disabled="chat.isConversationRunning(conversation.id)"
                @click="pendingDeleteConversationId = conversation.id"
              >×</button>
            </div>
          </div>
          <section
            v-for="folder in chat.folders"
            :key="folder.id"
            class="chat-folder"
            data-testid="chat-folder"
            @dragover.prevent
            @drop="dropIntoFolder(folder.id)"
          >
            <div class="chat-folder-heading">
              <strong>{{ folder.name }}</strong>
              <div class="chat-folder-actions">
                <span>{{ chat.conversationsInFolder(folder.id).length }}</span>
                <button
                  type="button"
                  data-testid="chat-new-conversation-in-folder"
                  :aria-label="`在 ${folder.name} 中新建对话`"
                  title="在此文件夹中新建对话"
                  @click="chat.newConversation(folder.id)"
                >+</button>
                <button
                  type="button"
                  data-testid="chat-delete-folder"
                  :aria-label="`删除文件夹：${folder.name}`"
                  title="删除文件夹，对话将移回未归档"
                  @click="chat.deleteFolder(folder.id)"
                >×</button>
              </div>
            </div>
            <div class="chat-history-list">
              <div
                v-for="conversation in chat.conversationsInFolder(folder.id)"
                :key="conversation.id"
                class="chat-history-row"
              >
                <button
                  type="button"
                  class="chat-history-item"
                  data-testid="chat-history-item"
                  :aria-current="conversation.id === chat.currentConversationId ? 'true' : undefined"
                  :data-running="chat.isConversationRunning(conversation.id) ? 'true' : undefined"
                  draggable="true"
                  @dragstart="startDragging(conversation.id)"
                  @dragover.prevent.stop
                  @drop.prevent.stop="dropBeforeConversation(conversation.id, folder.id)"
                  @click="chat.selectConversation(conversation.id)"
                >
                  <span>{{ conversation.title }}</span>
                  <small v-if="chat.isConversationRunning(conversation.id)">生成中</small>
                </button>
                <div v-if="pendingDeleteConversationId === conversation.id" class="chat-history-delete-confirmation">
                  <button type="button" data-testid="chat-delete-confirm" @click="confirmDeleteConversation(conversation.id)">确认</button>
                  <button type="button" data-testid="chat-delete-cancel" @click="pendingDeleteConversationId = undefined">取消</button>
                </div>
                <button
                  v-else
                  type="button"
                  class="chat-history-delete"
                  data-testid="chat-delete-conversation"
                  :aria-label="`删除对话：${conversation.title}`"
                  :disabled="chat.isConversationRunning(conversation.id)"
                  @click="pendingDeleteConversationId = conversation.id"
                >×</button>
              </div>
            </div>
          </section>
        </div>
        <button
          v-if="chat.recentConversations.length || chat.folders.length"
          type="button"
          class="chat-clear-history"
          data-testid="chat-clear-history"
          :disabled="chat.hasRunningConversations"
          @click="chat.clearLocalHistory"
        >
          清除本地记录
        </button>
      </aside>

      <div class="chat-session">
        <div class="chat-current-location" data-testid="chat-current-folder" aria-live="polite">
          <span>当前位置</span>
          <strong>{{ currentFolderName || '未归档对话' }}</strong>
        </div>
        <div class="chat-transcript" aria-live="polite" aria-label="对话记录">
          <div v-if="chat.messages.length === 0" class="chat-empty-state">
            <strong data-testid="chat-empty-heading">
              {{ pendingFolderName ? `在“${pendingFolderName}”中开始新对话` : '开始一轮对话' }}
            </strong>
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
                v-else-if="providerStatus.state === 'ready' && chat.canRetry(message)"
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

        <form
          v-if="providerStatus.state === 'ready'"
          class="chat-composer"
          aria-label="发送消息"
          @submit.prevent="submitMessage"
        >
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
const showFolderForm = ref(false)
const folderName = ref('')
const draggedConversationId = ref<string>()
const pendingDeleteConversationId = ref<string>()
const { status: providerStatus, loadStatus } = useChatProviderStatus()

const missingProviderFields = computed(() => providerStatus.value.state === 'missing'
  ? providerStatus.value.fields.map((field) => CHAT_PROVIDER_FIELD_LABELS[field]).join('、')
  : '')
const pendingFolderName = computed(() => chat.folders.find(
  (folder) => folder.id === chat.pendingFolderId,
)?.name ?? '')
const currentFolderName = computed(() => chat.folders.find(
  (folder) => folder.id === chat.currentFolderId,
)?.name ?? '')

async function submitMessage() {
  const source = draft.value
  if (!source.trim() || chat.isRunning) return
  draft.value = ''
  await chat.send(source)
}

function createFolder() {
  if (!chat.createFolder(folderName.value)) return
  folderName.value = ''
  showFolderForm.value = false
}

function startDragging(conversationId: string) {
  draggedConversationId.value = conversationId
}

function dropIntoFolder(folderId?: string) {
  if (!draggedConversationId.value) return
  chat.moveConversationToFolder(draggedConversationId.value, folderId)
  draggedConversationId.value = undefined
}

function dropBeforeConversation(targetId: string, folderId?: string) {
  if (!draggedConversationId.value) return
  chat.reorderConversation(draggedConversationId.value, targetId, folderId)
  draggedConversationId.value = undefined
}

function confirmDeleteConversation(conversationId: string) {
  if (pendingDeleteConversationId.value !== conversationId) return
  chat.deleteConversation(conversationId)
  pendingDeleteConversationId.value = undefined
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
