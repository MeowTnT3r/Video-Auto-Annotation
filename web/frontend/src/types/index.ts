export interface Tag {
  id: number
  name: string
  value: string
  description: string | null
  is_system: boolean
  is_active: boolean
  created_at: string
  updated_at: string
}

export interface TagCreate {
  name: string
  value: string
  description?: string
}

export interface TagUpdate {
  name?: string
  description?: string | null
  is_active?: boolean
}

export interface TagListResponse {
  tags: Tag[]
  total: number
}

export type TaskStatus = 'pending' | 'processing' | 'completed' | 'partial' | 'failed' | 'cancelled'
export type VideoStatus = 'pending' | 'processing' | 'completed' | 'failed'

export interface Task {
  id: number
  name: string
  status: TaskStatus
  created_at: string
  started_at: string | null
  completed_at: string | null
  total_videos: number
  processed_videos: number
  successful_videos: number
  failed_videos: number
  current_video: string | null
  max_workers: number
  progress: number
}

export interface TaskCreate {
  name: string
  video_paths?: string[]
  max_workers?: number
}

export interface TaskDetail extends Task {
  video_annotations: VideoAnnotation[]
}

export interface TaskListResponse {
  tasks: Task[]
  total: number
}

export interface VideoAnnotation {
  id: number
  task_id: number
  file_name: string
  file_path: string
  status: VideoStatus
  description: string | null
  tags: string[]
  duration_seconds: number | null
  is_abnormal: boolean
  abnormality_reason: string | null
  confidence_scores: Record<string, number> | null
  segments: AnnotationSegment[]
  keyframes: AnnotationKeyframe[]
  provider_name: string | null
  indexed: boolean
  processing_timestamp: string | null
  error_message: string | null
}

export interface AnnotationSegment {
  start_seconds: number
  end_seconds: number
  description: string
}

export interface AnnotationKeyframe {
  frame_idx: number
  timestamp_sec: number
  thumbnail_url: string
}

export interface AnnotationUpdate {
  description?: string
  tags?: string[]
  segments?: AnnotationSegment[]
}

export type AnnotationIngestStatus = 'indexed' | 'skipped' | 'failed'

export interface AnnotationIngestResponse {
  annotation_id: number
  status: AnnotationIngestStatus
  indexed: boolean
  reason: string | null
}

export interface KnowledgeReingestFailure {
  annotation_id: number
  file_name: string
  reason: string
}

export interface KnowledgeReingestResponse {
  total: number
  indexed: number
  skipped: number
  failed: number
  failures?: KnowledgeReingestFailure[]
}

export interface AnnotationExportResponse {
  task_id: number
  task_name: string
  total_videos_processed: number
  successful_annotations: number
  failed_annotations: number
  annotations: VideoAnnotation[]
  processing_start_time: string | null
  processing_end_time: string | null
  export_timestamp: string
}

export interface Setting {
  id: number
  key: string
  value: string | null
  encrypted: boolean
  updated_at: string
}

export interface SettingCreate {
  key: string
  value: string
}

export interface SettingUpdate {
  value: string
}

export interface SettingListResponse {
  settings: Setting[]
  total: number
}

export interface ProviderConfigurationUpdate {
  presets: ProviderPreset[]
  current_provider: string
  fallback_chain: string[]
}

export interface ProviderCapabilities {
  supports_image_base64: boolean
  supports_image_url: boolean
  supports_video_url: boolean
  max_images: number
  max_payload_bytes: number
  [key: string]: unknown
}

export interface ProviderPreset {
  name: string
  type: string
  base_url: string
  model: string
  api_key: string
  capabilities: ProviderCapabilities
  [key: string]: unknown
}

export interface MessageResponse {
  message: string
  success: boolean
  data?: Record<string, unknown>
}

export type SearchGranularity = 'video' | 'segment'
export type SearchSource = 'vector' | 'fts'

export interface KnowledgeSearchCriteria {
  query: string
  limit: number
  tags: string[]
  minDuration?: number
  maxDuration?: number
  granularity?: SearchGranularity
}

export interface KnowledgeSearchResult {
  annotation_id: number
  file_name: string
  granularity: SearchGranularity
  relevance: number
  segment_index: number | null
  start_seconds: number | null
  end_seconds: number | null
  segment_description: string | null
  sources: SearchSource[]
}

export interface KnowledgeSearchResponse {
  query: string
  total: number
  results: KnowledgeSearchResult[]
  library_empty: boolean
  degraded: boolean
}

export interface GroupedKnowledgeSearchResult {
  annotationId: number
  fileName: string
  relevance: number
  sources: SearchSource[]
  hits: KnowledgeSearchResult[]
}

export interface WsProgressData {
  type?: string
  task_id: number
  event?: string
  from_provider?: string
  to_provider?: string
  current_video?: string | null
  processed_videos?: number
  total_videos?: number
  successful_videos?: number
  failed_videos?: number
  progress?: number
  status?: TaskStatus
  message?: string
  error?: string
  result?: Record<string, unknown>
}

export interface ChatRequest {
  message: string
  run_id: string
  thread_id?: string
}

interface ChatEventEnvelope {
  thread_id: string
  sequence: number
}

export interface ChatTextDeltaEvent extends ChatEventEnvelope {
  type: 'text_delta'
  delta: string
}

export interface ChatToolCallStartEvent extends ChatEventEnvelope {
  type: 'tool_call_start'
  name: string
  arguments: Record<string, unknown>
}

export interface ChatToolCallResultEvent extends ChatEventEnvelope {
  type: 'tool_call_result'
  name: string
  result: Record<string, unknown>
  completed_during_cancellation?: boolean
}

export type ChatStreamErrorCode =
  | 'chat_model_unavailable'
  | 'tool_failure'
  | 'internal_stream_error'

export interface ChatErrorEvent extends ChatEventEnvelope {
  type: 'error'
  code: ChatStreamErrorCode
  message: string
}

export interface ChatFinalAnswerEvent extends ChatEventEnvelope {
  type: 'final_answer'
  run_id: string
  text: string
}

export interface ChatDoneEvent extends ChatEventEnvelope {
  type: 'done'
  reason?: 'cancelled'
}

export type ChatSseEvent =
  | ChatTextDeltaEvent
  | ChatToolCallStartEvent
  | ChatToolCallResultEvent
  | ChatErrorEvent
  | ChatFinalAnswerEvent
  | ChatDoneEvent

export interface ChatCancelRequest {
  thread_id: string
}

export interface ChatCancelResponse {
  thread_id: string
  cancelled: boolean
}
