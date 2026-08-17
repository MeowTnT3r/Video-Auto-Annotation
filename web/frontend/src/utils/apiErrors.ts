import axios from 'axios'

export function apiErrorStatus(error: unknown) {
  return axios.isAxiosError(error) && typeof error.response?.status === 'number'
    ? error.response.status
    : null
}

export function apiErrorDetail(error: unknown) {
  if (!axios.isAxiosError(error)) return null
  const detail = error.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (!Array.isArray(detail)) return null

  return detail
    .map((item) => typeof item?.msg === 'string' ? item.msg : null)
    .filter(Boolean)
    .join('；') || null
}
