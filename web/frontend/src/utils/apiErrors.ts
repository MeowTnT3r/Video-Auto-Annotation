import axios from 'axios'

export type ApiValidationIssue = {
  message: string
  field?: string
  type?: string
}

export type ApiErrorInfo = {
  message: string
  code?: string
  field?: string
  validationIssues: ApiValidationIssue[]
}

function apiResponseDetail(error: unknown): unknown {
  if (axios.isAxiosError(error)) return error.response?.data?.detail
  return error && typeof error === 'object' && 'response' in error
    ? (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
    : null
}

export function apiErrorInfo(error: unknown, fallback: string): ApiErrorInfo {
  const detail = apiResponseDetail(error)
  if (typeof detail === 'string') {
    return { message: detail, validationIssues: [] }
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const message = 'message' in detail && typeof detail.message === 'string' ? detail.message : fallback
    const code = 'code' in detail && typeof detail.code === 'string' ? detail.code : undefined
    const field = 'field' in detail && typeof detail.field === 'string' ? detail.field : undefined
    return { message, code, field, validationIssues: [] }
  }
  if (Array.isArray(detail)) {
    const validationIssues = detail.flatMap<ApiValidationIssue>((item) => {
      if (!item || typeof item !== 'object' || !('msg' in item) || typeof item.msg !== 'string') return []
      const location = 'loc' in item && Array.isArray(item.loc) ? item.loc : []
      const field = location.at(-1)
      return [{
        message: item.msg,
        field: typeof field === 'string' ? field : undefined,
        type: 'type' in item && typeof item.type === 'string' ? item.type : undefined,
      }]
    })
    return {
      message: validationIssues.map((issue) => issue.message).join('；') || fallback,
      field: validationIssues[0]?.field,
      validationIssues,
    }
  }
  return { message: fallback, validationIssues: [] }
}

export function apiErrorStatus(error: unknown) {
  return axios.isAxiosError(error) && typeof error.response?.status === 'number'
    ? error.response.status
    : null
}

export function apiErrorDetail(error: unknown) {
  const detail = apiResponseDetail(error)
  if (typeof detail === 'string') return detail
  if (!Array.isArray(detail)) return null

  return detail
    .map((item) => typeof item?.msg === 'string' ? item.msg : null)
    .filter(Boolean)
    .join('；') || null
}

export function apiErrorMessage(error: unknown, fallback: string) {
  return apiErrorDetail(error) ?? (error instanceof Error && error.message ? error.message : fallback)
}

export function isCancelledRequest(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
    || Boolean(error && typeof error === 'object' && 'code' in error
      && (error as { code?: unknown }).code === 'ERR_CANCELED')
}
