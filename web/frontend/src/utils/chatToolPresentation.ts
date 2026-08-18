export function isSensitiveField(key: string): boolean {
  const normalized = key.replace(/[^a-z0-9]/gi, '').toLowerCase()
  return /(?:apikey|accesstoken|refreshtoken|token|password|passwd|pwd|secret|secretkey|privatekey|authorization|credential)s?$/.test(normalized)
}

const TOOL_LABELS: Record<string, string> = {
  create_task: '创建任务',
  get_task: '查询任务',
  retry_task: '重试任务',
  cancel_task: '取消任务',
  search_videos: '检索视频素材',
  reingest_annotation: '重新入库标注记录',
  list_tags: '查询标签',
  create_tag: '创建标签',
  set_tag_active: '设置标签状态',
  get_provider_status: '查询 Provider 状态',
  remember_memory: '记住用户偏好',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function redactSensitiveData(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redactSensitiveData)
  if (!isRecord(value)) return value
  return Object.fromEntries(Object.entries(value).map(([key, child]) => [
    key,
    isSensitiveField(key) ? '***' : redactSensitiveData(child),
  ]))
}

export function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? `执行工具 ${name}`
}

export function summarizeToolArguments(
  name: string,
  argumentsValue: Record<string, unknown>,
): string {
  if (name === 'search_videos' && typeof argumentsValue.query === 'string') {
    return `查询“${argumentsValue.query}”`
  }
  if (typeof argumentsValue.task_id === 'number') return `任务 #${argumentsValue.task_id}`
  if (typeof argumentsValue.annotation_id === 'number') {
    return `标注记录 #${argumentsValue.annotation_id}`
  }
  if (typeof argumentsValue.name === 'string') return `名称“${argumentsValue.name}”`
  const count = Object.keys(argumentsValue).length
  return count === 0 ? '无需参数' : `已提供 ${count} 项参数`
}

export function toolResultFailed(result: Record<string, unknown>): boolean {
  return result.ok === false
}

export function summarizeToolResult(result: Record<string, unknown>): string {
  if (toolResultFailed(result)) {
    return `执行失败：${typeof result.error === 'string' ? result.error : '工具未返回具体原因。'}`
  }
  const data = isRecord(result.data) ? result.data : undefined
  if (typeof data?.total === 'number') return `已完成，返回 ${data.total} 项`
  if (typeof data?.task_id === 'number') return `已完成，任务 #${data.task_id}`
  if (typeof data?.annotation_id === 'number') return `已完成，标注记录 #${data.annotation_id}`
  return '执行完成'
}
