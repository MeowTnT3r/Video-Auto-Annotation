import axios from 'axios'
import type {
  TagListResponse,
  Tag,
  TagCreate,
  TagUpdate,
  MessageResponse,
  TaskListResponse,
  Task,
  TaskCreate,
  TaskDetail,
  VideoAnnotation,
  AnnotationExportResponse,
  AnnotationUpdate,
  AnnotationIngestResponse,
  SettingListResponse,
  Setting,
  SettingCreate,
  SettingUpdate,
  ProviderConfigurationUpdate,
  KnowledgeSearchCriteria,
  KnowledgeSearchResponse,
  KnowledgeReingestResponse,
  ChatCancelRequest,
  ChatCancelResponse,
} from '@/types'

const http = axios.create({
  baseURL: '/api',
  timeout: 30000,
})

// Tags
export const tagsApi = {
  list: (activeOnly = false) =>
    http.get<TagListResponse>('/tags', { params: { active_only: activeOnly } }),
  get: (id: number) => http.get<Tag>(`/tags/${id}`),
  create: (data: TagCreate) => http.post<Tag>('/tags', data),
  update: (id: number, data: TagUpdate) => http.put<Tag>(`/tags/${id}`, data),
  delete: (id: number) => http.delete<MessageResponse>(`/tags/${id}`),
  activeValues: () => http.get<MessageResponse>('/tags/values/active'),
}

// Tasks
export const tasksApi = {
  list: (skip = 0, limit = 50) =>
    http.get<TaskListResponse>('/tasks', { params: { skip, limit } }),
  get: (id: number) => http.get<TaskDetail>(`/tasks/${id}`),
  create: (data: TaskCreate) => http.post<Task>('/tasks', data),
  createWithUpload: (formData: FormData) =>
    http.post<Task>('/tasks/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  start: (id: number) => http.post<MessageResponse>(`/tasks/${id}/start`),
  cancel: (id: number) => http.post<MessageResponse>(`/tasks/${id}/cancel`),
  retry: (id: number) => http.post<MessageResponse>(`/tasks/${id}/retry`),
  delete: (id: number) => http.delete<MessageResponse>(`/tasks/${id}`),
}

// Annotations
export const annotationsApi = {
  list: (taskId: number, signal?: AbortSignal) =>
    http.get<VideoAnnotation[]>(`/annotations/task/${taskId}`, { signal }),
  summary: (taskId: number) =>
    http.get<AnnotationExportResponse>(`/annotations/task/${taskId}/summary`),
  download: (taskId: number) =>
    http.get<Blob>(`/annotations/task/${taskId}/download`, { responseType: 'blob' }),
  get: (id: number, signal?: AbortSignal) =>
    http.get<VideoAnnotation>(`/annotations/video/${id}`, { signal }),
  update: (id: number, data: AnnotationUpdate) =>
    http.patch<VideoAnnotation>(`/annotations/video/${id}`, data),
  reingest: (id: number, signal?: AbortSignal) =>
    http.post<AnnotationIngestResponse>(`/knowledge/ingest/${id}`, undefined, { signal }),
  delete: (id: number) => http.delete<MessageResponse>(`/annotations/video/${id}`),
}

// Knowledge base
export const knowledgeApi = {
  search: (criteria: KnowledgeSearchCriteria, signal?: AbortSignal) => {
    const params = new URLSearchParams()
    params.set('q', criteria.query)
    params.set('limit', String(criteria.limit))
    criteria.tags.forEach((tag) => params.append('tags', tag))
    if (criteria.minDuration !== undefined) params.set('min_duration', String(criteria.minDuration))
    if (criteria.maxDuration !== undefined) params.set('max_duration', String(criteria.maxDuration))
    if (criteria.granularity) params.set('granularity', criteria.granularity)
    return http.get<KnowledgeSearchResponse>('/search', { params, signal })
  },
  reingestAll: (signal?: AbortSignal) =>
    http.post<KnowledgeReingestResponse>('/knowledge/reingest', undefined, {
      signal,
      timeout: 0,
    }),
}

// Settings
export const settingsApi = {
  list: (signal?: AbortSignal) => http.get<SettingListResponse>('/settings', { signal }),
  get: (key: string, signal?: AbortSignal) => http.get<Setting>(`/settings/${key}`, { signal }),
  create: (data: SettingCreate, signal?: AbortSignal) =>
    http.post<Setting>('/settings', data, { signal }),
  update: (key: string, data: SettingUpdate, signal?: AbortSignal) =>
    http.put<Setting>(`/settings/${key}`, data, { signal }),
  updateProviderConfiguration: (data: ProviderConfigurationUpdate, signal?: AbortSignal) =>
    http.put<SettingListResponse>('/settings/provider-config', data, { signal }),
  delete: (key: string, signal?: AbortSignal) =>
    http.delete<MessageResponse>(`/settings/${key}`, { signal }),
  testApiKey: (signal?: AbortSignal) =>
    http.post<MessageResponse>('/settings/api-key/test', undefined, { signal }),
  testProvider: (provider: string, signal?: AbortSignal) =>
    http.post<MessageResponse>('/settings/provider/test', { provider }, { signal }),
}

// Health
export const healthApi = {
  check: () => http.get<{ status: string; message: string }>('/health'),
}

// Conversation lifecycle; task cancellation intentionally remains in tasksApi.
export const chatApi = {
  cancel: (data: ChatCancelRequest) => http.post<ChatCancelResponse>('/chat/cancel', data),
}
