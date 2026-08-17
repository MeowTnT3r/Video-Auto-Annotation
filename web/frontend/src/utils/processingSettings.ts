import type { Setting } from '@/types'

export function readMaxWorkers(settings: readonly Setting[]): number {
  const value = settings.find((setting) => setting.key === 'max_workers')?.value ?? ''
  const parsed = Number.parseInt(value, 10)
  return Number.isInteger(parsed) && parsed >= 1 && parsed <= 10 ? parsed : 5
}
