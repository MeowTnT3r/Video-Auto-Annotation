import { isAxiosError } from 'axios'

import type { AnnotationIngestResponse } from '@/types'

export interface AnnotationReingestFeedback {
  kind: 'success' | 'warning' | 'error'
  message: string
}

export function annotationReingestFeedback(
  result: AnnotationIngestResponse,
): AnnotationReingestFeedback {
  if (result.status === 'indexed') {
    return { kind: 'success', message: '重新入库成功，当前记录已可在知识库中检索。' }
  }
  if (result.status === 'skipped') {
    return {
      kind: 'warning',
      message: `重新入库已跳过：${result.reason || '这条记录不符合入库条件。'}`,
    }
  }
  return {
    kind: 'error',
    message: `重新入库失败：${result.reason || '知识库未能处理这条记录，请稍后重试。'}`,
  }
}

export function annotationReingestRequestError(cause: unknown): AnnotationReingestFeedback {
  if (isAxiosError<{ detail?: string }>(cause) && cause.response?.status === 503) {
    const detail = cause.response.data?.detail?.replace(/^知识库不可用[:：]\s*/, '')
    return {
      kind: 'error',
      message: `知识库当前不可用${detail ? `：${detail}` : ''}。记录内容已保留，请稍后重试。`,
    }
  }
  return {
    kind: 'error',
    message: '重新入库请求失败，记录内容已保留，请检查连接后重试。',
  }
}
