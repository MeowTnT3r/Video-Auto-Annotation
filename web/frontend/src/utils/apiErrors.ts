import axios from 'axios'

export function apiErrorStatus(error: unknown) {
  return axios.isAxiosError(error) && typeof error.response?.status === 'number'
    ? error.response.status
    : null
}

export function apiErrorDetail(error: unknown) {
  const detail = axios.isAxiosError(error)
    ? error.response?.data?.detail
    : error && typeof error === 'object' && 'response' in error
      ? (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
      : null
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
