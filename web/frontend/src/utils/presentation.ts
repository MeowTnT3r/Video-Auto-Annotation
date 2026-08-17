import type { TaskStatus, VideoStatus } from '@/types'

type DisplayStatus = TaskStatus | VideoStatus

const STATUS_LABELS: Record<DisplayStatus, string> = {
  pending: '等待处理',
  processing: '处理中',
  completed: '处理完成',
  partial: '部分完成',
  failed: '处理失败',
  cancelled: '已取消',
}

export function statusLabel(status: DisplayStatus) {
  return STATUS_LABELS[status]
}

export function formatSeconds(seconds: number | null) {
  return typeof seconds === 'number' && Number.isFinite(seconds) ? `${seconds.toFixed(1)} 秒` : '未知'
}

export function formatDateTime(value: string | null) {
  if (!value) return '时间未知'
  const normalized = value.endsWith('Z') || value.includes('+') ? value : `${value}Z`
  return new Date(normalized).toLocaleString('zh-CN')
}

const timePointFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })

export function formatTimeRange(start: number | null, end: number | null) {
  if (start === null || end === null || !Number.isFinite(start) || !Number.isFinite(end)) {
    return '时间范围未知'
  }
  return `${timePointFormatter.format(start)} 秒至 ${timePointFormatter.format(end)} 秒`
}

export function parsePositiveInteger(value: unknown) {
  const candidate = Array.isArray(value) ? value[0] : value
  const parsed = Number(candidate)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}
