import { isAxiosError } from 'axios'

import type { AnnotationSegment, AnnotationUpdate, VideoAnnotation } from '@/types'

export type DraftSegment = AnnotationSegment & { key: number }
export interface AnnotationDraft {
  description: string
  tags: string
  segments: DraftSegment[]
}
export type AnnotationFieldErrors = { description?: string; tags?: string }
export type AnnotationSegmentErrors = Record<number, Partial<Record<keyof AnnotationSegment, string>>>

export function parseDraftTags(value: string) {
  return value.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean)
}

export function normalizeDraftSegments(segments: DraftSegment[]): AnnotationSegment[] {
  return segments.map(({ start_seconds, end_seconds, description }) => ({
    start_seconds,
    end_seconds,
    description: description.trim(),
  }))
}

export function buildAnnotationUpdate(annotation: VideoAnnotation, draft: AnnotationDraft): AnnotationUpdate {
  const payload: AnnotationUpdate = {}
  const description = draft.description.trim()
  const tags = parseDraftTags(draft.tags)
  const segments = normalizeDraftSegments(draft.segments)
  if (description !== (annotation.description ?? '')) payload.description = description
  if (JSON.stringify(tags) !== JSON.stringify(annotation.tags)) payload.tags = tags
  if (JSON.stringify(segments) !== JSON.stringify(annotation.segments)) payload.segments = segments
  return payload
}

export function validateAnnotationDraft(draft: AnnotationDraft, duration: number | null) {
  const fieldErrors: AnnotationFieldErrors = {}
  const segmentErrors: AnnotationSegmentErrors = {}
  if (!draft.description.trim()) fieldErrors.description = '整段描述不能为空。'
  draft.segments.forEach((segment, index) => {
    const row: Partial<Record<keyof AnnotationSegment, string>> = {}
    if (!Number.isFinite(segment.start_seconds) || segment.start_seconds < 0) row.start_seconds = '开始时间必须是非负数。'
    else if (duration !== null && segment.start_seconds > duration) row.start_seconds = `开始时间不能超过视频时长 ${duration} 秒。`
    if (!Number.isFinite(segment.end_seconds) || segment.end_seconds < 0) row.end_seconds = '结束时间必须是非负数。'
    else if (Number.isFinite(segment.start_seconds) && segment.end_seconds < segment.start_seconds) row.end_seconds = '结束时间不能早于开始时间。'
    else if (duration !== null && segment.end_seconds > duration) row.end_seconds = `结束时间不能超过视频时长 ${duration} 秒。`
    if (!segment.description.trim()) row.description = '分段描述不能为空。'
    if (Object.keys(row).length) segmentErrors[index] = row
  })
  return { fieldErrors, segmentErrors }
}

export function annotationUpdateErrors(cause: unknown): {
  fieldErrors: AnnotationFieldErrors
  segmentErrors: AnnotationSegmentErrors
  saveError: string
} | null {
  if (!isAxiosError<{ detail?: unknown }>(cause)) return null
  const detail = cause.response?.data?.detail
  const fieldErrors: AnnotationFieldErrors = {}
  const segmentErrors: AnnotationSegmentErrors = {}
  let saveError = ''
  if (typeof detail === 'string') {
    const segmentMatch = detail.match(/第\s*(\d+)\s*个分段/)
    if (segmentMatch) {
      const field = detail.includes('开始时间')
        ? 'start_seconds'
        : detail.includes('结束时间') ? 'end_seconds' : 'description'
      segmentErrors[Number(segmentMatch[1]) - 1] = { [field]: detail }
    }
    else if (detail.includes('标签')) fieldErrors.tags = detail
    else if (detail.includes('描述')) fieldErrors.description = detail
    else saveError = detail
    return { fieldErrors, segmentErrors, saveError }
  }
  if (!Array.isArray(detail)) return null
  let mapped = false
  for (const issue of detail) {
    if (!issue || typeof issue !== 'object') continue
    const record = issue as { loc?: unknown; msg?: unknown }
    const loc = Array.isArray(record.loc) ? record.loc : []
    const message = typeof record.msg === 'string' ? record.msg : '输入不符合服务端要求。'
    const segmentPosition = loc.indexOf('segments')
    const index = segmentPosition >= 0 && typeof loc[segmentPosition + 1] === 'number' ? loc[segmentPosition + 1] as number : -1
    const field = loc.at(-1)
    if (index >= 0 && (field === 'start_seconds' || field === 'end_seconds' || field === 'description')) {
      segmentErrors[index] = { ...segmentErrors[index], [field]: message }
    } else if (loc.includes('description')) fieldErrors.description = message
    else if (loc.includes('tags')) fieldErrors.tags = message
    else saveError = message
    mapped = true
  }
  return mapped ? { fieldErrors, segmentErrors, saveError } : null
}
