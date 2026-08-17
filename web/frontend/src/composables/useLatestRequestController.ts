import { onBeforeUnmount } from 'vue'

export function useLatestRequestController() {
  let current: AbortController | undefined

  function begin(): AbortController {
    current?.abort()
    current = new AbortController()
    return current
  }

  function isCurrent(controller: AbortController): boolean {
    return current === controller && !controller.signal.aborted
  }

  function finish(controller: AbortController): boolean {
    if (current !== controller) return false
    current = undefined
    return true
  }

  function abort() {
    current?.abort()
    current = undefined
  }

  onBeforeUnmount(abort)

  return { begin, isCurrent, finish, abort }
}
