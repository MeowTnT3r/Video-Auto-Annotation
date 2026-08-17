<template>
  <div class="tags-view">
    <header class="tags-intro">
      <div>
        <h2 id="tag-list-heading" tabindex="-1">维护标签体系</h2>
        <p>统一模型分析与人工复核使用的分类口径。停用标签不会删除既有标注记录。</p>
      </div>
      <n-button ref="createButtonRef" type="primary" aria-label="创建标签" @click="openCreateModal">
        <template #icon><n-icon :component="AddOutline" /></template>
        创建标签
      </n-button>
    </header>

    <section class="tags-workbench" aria-labelledby="tags-workbench-title">
      <div class="tags-toolbar">
        <div class="tags-summary">
          <h3 id="tags-workbench-title">标签目录</h3>
          <dl aria-label="标签数量摘要">
            <div><dt>当前</dt><dd>{{ tagStore.tags.length }}</dd></div>
            <div><dt>启用</dt><dd>{{ activeTagCount }}</dd></div>
            <div><dt>系统</dt><dd>{{ systemTagCount }}</dd></div>
          </dl>
        </div>
        <div class="tags-filters">
          <label class="inactive-filter">
            <span>显示停用标签</span>
            <n-switch
              v-model:value="showInactive"
              aria-label="显示停用标签"
              :loading="tagStore.loading"
              :disabled="tagStore.loading"
              @update:value="loadTags"
            />
          </label>
          <n-button secondary :loading="tagStore.loading" :disabled="tagStore.loading" aria-label="刷新标签" @click="loadTags">
            <template #icon><n-icon :component="RefreshOutline" /></template>
            刷新
          </n-button>
        </div>
      </div>

      <n-alert v-if="loadError" class="tags-load-error" type="error" role="alert">
        <div class="inline-feedback">
          <span>{{ loadError }}</span>
          <n-button text aria-label="重新加载标签" @click="loadTags">重试</n-button>
        </div>
      </n-alert>

      <div v-if="tagStore.loading" class="tag-skeleton-list" aria-label="正在加载标签">
        <div v-for="index in 3" :key="index" class="tag-skeleton-row" aria-hidden="true">
          <n-skeleton height="18px" width="30%" />
          <n-skeleton text :repeat="2" />
          <n-skeleton height="32px" width="120px" />
        </div>
      </div>

      <template v-else>
        <section v-if="tagStore.tags.length === 0 && !loadError" class="tags-empty" aria-label="标签空状态">
          <n-icon :component="PricetagsOutline" aria-hidden="true" />
          <strong>还没有标签</strong>
          <p>创建后可在任务中使用，帮助模型保持稳定的分类口径。</p>
          <n-button size="small" aria-label="创建第一个标签" @click="openCreateModal">创建标签</n-button>
        </section>

        <div v-else class="tag-list" role="list" aria-label="标签列表">
          <article
            v-for="tag in tagStore.tags"
            :key="tag.id"
            class="tag-row"
            :class="{ 'is-inactive': !tag.is_active, 'is-system': tag.is_system }"
            role="listitem"
            :aria-label="`${tag.name}标签信息`"
            :aria-busy="isTagMutating(tag.id)"
          >
            <div class="tag-identity">
              <div class="tag-name-line">
                <h4>{{ tag.name }}</h4>
                <code>{{ tag.value }}</code>
              </div>
              <span class="tag-updated">更新于 {{ formatTime(tag.updated_at) }}</span>
            </div>

            <p class="tag-description">{{ tag.description ?? '未填写描述' }}</p>

            <div class="tag-statuses" aria-label="标签状态">
              <span v-if="tag.is_system" class="status-label is-system">
                <n-icon :component="ShieldCheckmarkOutline" aria-hidden="true" />
                系统标签
              </span>
              <span class="status-label" :class="tag.is_active ? 'is-active' : 'is-disabled'">
                {{ tag.is_active ? '启用中' : '已停用' }}
              </span>
              <span v-if="tag.is_system" class="protected-note">系统标签不能停用或删除</span>
            </div>

            <div class="tag-actions" :aria-label="`${tag.name}标签操作`">
              <n-button
                v-if="tag.is_active && !tag.is_system"
                size="small"
                quaternary
                :aria-label="`停用标签 ${tag.name}`"
                :loading="isTagMutating(tag.id)"
                :disabled="isTagMutating(tag.id)"
                @click="handleToggleActive(tag)"
              >停用</n-button>
              <n-button
                v-else-if="!tag.is_system"
                size="small"
                quaternary
                :aria-label="`启用标签 ${tag.name}`"
                :loading="isTagMutating(tag.id)"
                :disabled="isTagMutating(tag.id)"
                @click="handleToggleActive(tag)"
              >启用</n-button>
              <n-button size="small" quaternary :aria-label="`编辑标签 ${tag.name}`" @click="openEditModal(tag)">编辑</n-button>
              <n-button
                v-if="!tag.is_system"
                size="small"
                type="error"
                quaternary
                :aria-label="`删除标签 ${tag.name}`"
                @click="openDeleteModal(tag)"
              >删除</n-button>
            </div>

            <p
              v-if="tagFeedback[tag.id]"
              class="tag-row-feedback"
              :class="{ 'is-error': tagMutationFailed[tag.id] }"
              :role="tagMutationFailed[tag.id] ? 'alert' : 'status'"
              aria-live="polite"
            >
              {{ tagFeedback[tag.id] }}
            </p>
          </article>
        </div>
      </template>

      <p v-if="listFeedback" class="list-feedback" role="status" aria-live="polite">
        <n-icon :component="CheckmarkCircleOutline" aria-hidden="true" />
        {{ listFeedback }}
      </p>
    </section>

    <n-modal
      v-model:show="showModal"
      preset="card"
      class="tag-modal"
      :title="isEditing ? '编辑标签' : '创建标签'"
      :mask-closable="false"
      :closable="false"
      @after-leave="restoreDialogFocus"
    >
      <p class="modal-intro">{{ isEditing ? '修改展示名称与说明，标签取值保持不变。' : '创建可复用的分类口径，名称和取值均为必填。' }}</p>
      <n-form ref="formRef" class="tag-form" :model="formModel" :rules="formRules" label-placement="top" @submit.prevent="handleSubmit">
        <n-alert v-if="formError" type="error" role="alert">{{ formError }}</n-alert>
        <n-form-item label="标签名称" path="name">
          <div class="form-control-stack">
            <n-input
              v-model:value="formModel.name"
              :input-props="{
                name: 'tag-name',
                'aria-describedby': fieldErrors.name ? 'tag-name-server-error' : undefined,
              }"
              placeholder="如：非法入侵"
              maxlength="100"
              show-count
              @update:value="clearFieldError('name')"
            />
            <p
              v-if="fieldErrors.name"
              id="tag-name-server-error"
              class="field-error"
              role="alert"
              data-testid="tag-name-server-error"
            >{{ fieldErrors.name }}</p>
          </div>
        </n-form-item>
        <n-form-item v-if="!isEditing" label="标签取值" path="value">
          <div class="form-control-stack">
            <n-input
              v-model:value="formModel.value"
              :input-props="{
                name: 'tag-value',
                'aria-describedby': fieldErrors.value ? 'tag-value-help tag-value-server-error' : 'tag-value-help',
              }"
              placeholder="如：illegal_intrusion"
              maxlength="100"
              show-count
              @update:value="clearFieldError('value')"
            />
            <p id="tag-value-help" class="field-help">标签取值创建后不可修改，用于 API 与标注记录。</p>
            <p
              v-if="fieldErrors.value"
              id="tag-value-server-error"
              class="field-error"
              role="alert"
              data-testid="tag-value-server-error"
            >{{ fieldErrors.value }}</p>
          </div>
        </n-form-item>
        <div v-else class="immutable-field">
          <span>标签取值</span>
          <code>{{ formModel.value }}</code>
          <p>标签取值用于 API 与既有标注记录，编辑时保持不变。</p>
        </div>
        <n-form-item label="描述" path="description">
          <div class="form-control-stack">
            <n-input
              v-model:value="formModel.description"
              :input-props="{
                name: 'tag-description',
                'aria-describedby': fieldErrors.description ? 'tag-description-server-error' : undefined,
              }"
              type="textarea"
              placeholder="说明这个标签适用的画面或判定范围"
              :rows="4"
              maxlength="500"
              show-count
              @update:value="clearFieldError('description')"
            />
            <p class="field-help">可选。清楚说明使用边界，减少相近标签混用。</p>
            <p
              v-if="fieldErrors.description"
              id="tag-description-server-error"
              class="field-error"
              role="alert"
              data-testid="tag-description-server-error"
            >{{ fieldErrors.description }}</p>
          </div>
        </n-form-item>
      </n-form>
      <template #action>
        <div class="modal-actions">
          <n-button :disabled="submitting" @click="closeFormModal">取消</n-button>
          <n-button data-testid="submit-tag" type="primary" :loading="submitting" :disabled="submitting" @click="handleSubmit">
            {{ isEditing ? '保存修改' : '创建标签' }}
          </n-button>
        </div>
      </template>
    </n-modal>

    <n-modal
      v-model:show="showDeleteModal"
      preset="card"
      class="tag-modal tag-delete-modal"
      :title="deleteTarget ? `删除标签「${deleteTarget.name}」` : '删除标签'"
      :mask-closable="false"
      :closable="false"
      @after-leave="restoreDialogFocus"
    >
      <div class="delete-impact">
        <n-icon :component="WarningOutline" aria-hidden="true" />
        <div>
          <strong>这个操作不可撤销</strong>
          <p>删除后，这个标签不能再用于新任务；既有标注记录中的标签取值不会自动移除。</p>
        </div>
      </div>
      <n-alert v-if="deleteError" type="error" role="alert">{{ deleteError }}</n-alert>
      <template #action>
        <div class="modal-actions">
          <n-button :disabled="deleteSubmitting" @click="closeDeleteModal">取消</n-button>
          <n-button
            data-testid="confirm-delete-tag"
            type="error"
            :loading="deleteSubmitting"
            :disabled="deleteSubmitting"
            @click="handleDelete"
          >确认删除</n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, reactive } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import { useMessage } from 'naive-ui'
import type { FormInst, FormRules } from 'naive-ui'
import {
  AddOutline,
  CheckmarkCircleOutline,
  PricetagsOutline,
  RefreshOutline,
  ShieldCheckmarkOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import { useTagStore } from '@/stores/tag'
import type { Tag, TagCreate, TagUpdate } from '@/types'

const message = useMessage()
const tagStore = useTagStore()

const showInactive = ref(false)
const showModal = ref(false)
const isEditing = ref(false)
const submitting = ref(false)
const loadError = ref('')
const formError = ref('')
type TagField = 'name' | 'value' | 'description'
const fieldErrors = reactive<Partial<Record<TagField, string>>>({})
const showDeleteModal = ref(false)
const deleteTarget = ref<Tag | null>(null)
const deleteSubmitting = ref(false)
const deleteError = ref('')
const listFeedback = ref('')
const mutatingTagIds = ref<Set<number>>(new Set())
const tagFeedback = reactive<Record<number, string>>({})
const tagMutationFailed = reactive<Record<number, boolean>>({})
const editingTagId = ref<number | null>(null)
const editingOriginalDescription = ref<string | null>(null)
const formRef = ref<FormInst | null>(null)
const createButtonRef = ref<ComponentPublicInstance | null>(null)
let dialogTrigger: HTMLElement | null = null

const activeTagCount = computed(() => tagStore.tags.filter((tag) => tag.is_active).length)
const systemTagCount = computed(() => tagStore.tags.filter((tag) => tag.is_system).length)

const formModel = reactive({
  name: '',
  value: '',
  description: '',
})

const formRules: FormRules = {
  name: { required: true, message: '请输入标签名称', trigger: 'blur' },
  value: { required: true, message: '请输入标签值', trigger: 'blur' },
}

function formatTime(iso: string) {
  if (!iso) return '-'
  const str = iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z'
  return new Date(str).toLocaleString('zh-CN')
}

async function loadTags() {
  loadError.value = ''
  try {
    await tagStore.fetchTags(!showInactive.value)
  } catch {
    loadError.value = '标签加载失败，请检查后端连接后重试。'
  }
}

function apiErrorDetail(error: unknown, fallback: string) {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail !== 'string') return fallback
  if (detail.includes('already exists')) return '标签名称或取值已存在，请修改后重试。'
  if (detail.includes('Cannot deactivate system tags')) return '系统标签不能停用。'
  if (detail.includes('Cannot delete system tags')) return '系统标签不能删除。'
  return detail
}

function clearFieldError(field: TagField) {
  delete fieldErrors[field]
}

function clearFormErrors() {
  formError.value = ''
  clearFieldError('name')
  clearFieldError('value')
  clearFieldError('description')
}

function applyFormFailure(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail

  if (Array.isArray(detail)) {
    const labels: Record<TagField, string> = {
      name: '标签名称',
      value: '标签取值',
      description: '描述',
    }
    for (const issue of detail) {
      const location = (issue as { loc?: unknown }).loc
      const candidate: unknown = Array.isArray(location) ? location.at(-1) : undefined
      if (candidate !== 'name' && candidate !== 'value' && candidate !== 'description') continue
      const field: TagField = candidate
      const type = (issue as { type?: unknown }).type
      if (type === 'missing') fieldErrors[field] = `${labels[field]}不能为空。`
      else if (type === 'string_too_long') fieldErrors[field] = `${labels[field]}超过允许长度，请缩短后重试。`
      else if (type === 'string_too_short') fieldErrors[field] = `${labels[field]}长度不足，请补充后重试。`
      else fieldErrors[field] = `${labels[field]}输入不符合要求，请检查后重试。`
    }
    if (Object.keys(fieldErrors).length > 0) return
  }

  if (typeof detail === 'string' && detail.includes('already exists')) {
    const duplicateMessage = '标签名称或取值已存在，请修改后重试。'
    fieldErrors.name = duplicateMessage
    if (!isEditing.value) fieldErrors.value = duplicateMessage
    return
  }

  formError.value = apiErrorDetail(error, '保存标签失败，请稍后重试。')
}

function isTagMutating(id: number) {
  return mutatingTagIds.value.has(id)
}

function setTagMutating(id: number, mutating: boolean) {
  const next = new Set(mutatingTagIds.value)
  if (mutating) next.add(id)
  else next.delete(id)
  mutatingTagIds.value = next
}

function openCreateModal() {
  dialogTrigger = document.activeElement as HTMLElement | null
  clearFormErrors()
  isEditing.value = false
  editingTagId.value = null
  editingOriginalDescription.value = null
  formModel.name = ''
  formModel.value = ''
  formModel.description = ''
  showModal.value = true
}

function restoreDialogFocus() {
  const target = dialogTrigger ?? createButtonRef.value?.$el ?? null
  void nextTick(() => target?.focus())
}

function closeFormModal() {
  showModal.value = false
  restoreDialogFocus()
}

function openDeleteModal(tag: Tag) {
  if (tag.is_system) return
  dialogTrigger = document.activeElement as HTMLElement | null
  deleteTarget.value = tag
  deleteError.value = ''
  showDeleteModal.value = true
}

function closeDeleteModal() {
  showDeleteModal.value = false
  restoreDialogFocus()
}

function openEditModal(tag: Tag) {
  dialogTrigger = document.activeElement as HTMLElement | null
  clearFormErrors()
  isEditing.value = true
  editingTagId.value = tag.id
  editingOriginalDescription.value = tag.description
  formModel.name = tag.name
  formModel.value = tag.value
  formModel.description = tag.description ?? ''
  showModal.value = true
}

async function handleSubmit() {
  if (submitting.value) return
  clearFormErrors()
  try {
    await formRef.value?.validate()
  } catch {
    return
  }

  submitting.value = true
  try {
    if (isEditing.value && editingTagId.value) {
      const updateData: TagUpdate = { name: formModel.name }
      if (formModel.description !== (editingOriginalDescription.value ?? '')) {
        updateData.description = formModel.description.trim() ? formModel.description : null
      }
      await tagStore.updateTag(editingTagId.value, updateData)
      message.success('标签已更新')
    } else {
      const createData: TagCreate = {
        name: formModel.name,
        value: formModel.value,
      }
      if (formModel.description) createData.description = formModel.description
      await tagStore.createTag(createData)
      message.success('标签已创建')
    }
    closeFormModal()
  } catch (error: unknown) {
    applyFormFailure(error)
  } finally {
    submitting.value = false
  }
}

async function handleToggleActive(tag: Tag) {
  if (tag.is_system || isTagMutating(tag.id)) return
  setTagMutating(tag.id, true)
  delete tagFeedback[tag.id]
  try {
    const updated = await tagStore.updateTag(tag.id, { is_active: !tag.is_active })
    tagMutationFailed[tag.id] = false
    tagFeedback[tag.id] = updated.is_active ? '标签已启用' : '标签已停用'
  } catch (error: unknown) {
    tagMutationFailed[tag.id] = true
    tagFeedback[tag.id] = apiErrorDetail(error, '标签状态更新失败，原状态已保留。')
  } finally {
    setTagMutating(tag.id, false)
  }
}

async function handleDelete() {
  if (!deleteTarget.value || deleteSubmitting.value) return
  const target = deleteTarget.value
  deleteSubmitting.value = true
  deleteError.value = ''
  try {
    await tagStore.deleteTag(target.id)
    listFeedback.value = `标签「${target.name}」已删除`
    showDeleteModal.value = false
    await nextTick()
    document.getElementById('tag-list-heading')?.focus()
  } catch (error: unknown) {
    deleteError.value = apiErrorDetail(error, '删除标签失败，请稍后重试。')
  } finally {
    deleteSubmitting.value = false
  }
}

onMounted(() => {
  void loadTags()
})

onUnmounted(() => {
  tagStore.cancelPendingFetch()
})
</script>

<style src="@/styles/tags.css"></style>
