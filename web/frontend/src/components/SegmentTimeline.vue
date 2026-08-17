<template>
  <div class="segment-timeline">
    <div class="segment-timeline__track" aria-label="分段时间轴" :style="trackStyle">
      <button
        v-for="positioned in positionedSegments"
        :key="`${positioned.index}-${positioned.segment.start_seconds}-${positioned.segment.end_seconds}`"
        type="button"
        class="segment-timeline__segment"
        :class="{ 'is-selected': positioned.index === selectedIndex }"
        :style="segmentStyle(positioned)"
        :aria-label="segmentLabel(positioned.segment, positioned.index)"
        :aria-pressed="positioned.index === selectedIndex"
        @click="selectedIndex = positioned.index"
        @keydown.right.prevent="selectAdjacent(positioned.index, 1, $event)"
        @keydown.left.prevent="selectAdjacent(positioned.index, -1, $event)"
      >
        <span>{{ positioned.index + 1 }}</span>
      </button>
      <span
        v-for="keyframe in keyframes"
        :key="`${keyframe.frame_idx}-${keyframe.timestamp_sec}`"
        class="segment-timeline__keyframe"
        role="img"
        :style="keyframeStyle(keyframe.timestamp_sec)"
        :aria-label="`关键帧 ${formatTimelineSeconds(keyframe.timestamp_sec)}`"
      />
    </div>

    <article v-if="selectedSegment" class="segment-review" aria-live="polite">
      <div>
        <strong>已选择分段 {{ selectedIndex + 1 }}</strong>
        <span>{{ formatTimelineSeconds(selectedSegment.start_seconds) }}至 {{ formatTimelineSeconds(selectedSegment.end_seconds) }}</span>
        <p>{{ selectedSegment.description }}</p>
      </div>
      <figure v-if="nearestKeyframe">
        <img :src="nearestKeyframe.thumbnail_url" :alt="`最近关键帧 ${formatTimelineSeconds(nearestKeyframe.timestamp_sec)}`" />
        <figcaption>最近关键帧 {{ formatTimelineSeconds(nearestKeyframe.timestamp_sec) }}</figcaption>
      </figure>
    </article>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import type { AnnotationKeyframe, AnnotationSegment } from '@/types'

const props = defineProps<{
  durationSeconds: number
  segments: AnnotationSegment[]
  keyframes: AnnotationKeyframe[]
}>()

const minimumHitAreaFraction = 0.2
const selectedIndex = ref(0)
const selectedSegment = computed(() => props.segments[selectedIndex.value] ?? null)
const positionedSegments = computed(() => {
  const laneEnds: number[] = []
  const lanes = new Array<number>(props.segments.length)
  const ordered = props.segments
    .map((segment, index) => ({ index, range: normalizedRange(segment) }))
    .sort((left, right) => left.range.start - right.range.start || left.index - right.index)

  for (const item of ordered) {
    const visibleEnd = Math.max(
      item.range.end,
      item.range.start + props.durationSeconds * minimumHitAreaFraction,
    )
    let lane = laneEnds.findIndex((end) => end <= item.range.start)
    if (lane < 0) lane = laneEnds.length
    laneEnds[lane] = visibleEnd
    lanes[item.index] = lane
  }

  return props.segments.map((segment, index) => ({ segment, index, lane: lanes[index] ?? 0 }))
})
const laneCount = computed(() => Math.max(1, ...positionedSegments.value.map(({ lane }) => lane + 1)))
const trackStyle = computed(() => ({ height: `${laneCount.value * 48 + 32}px` }))
const nearestKeyframe = computed(() => {
  if (!selectedSegment.value || !props.keyframes.length) return null
  const midpoint = (selectedSegment.value.start_seconds + selectedSegment.value.end_seconds) / 2
  return props.keyframes.reduce((nearest, candidate) => (
    Math.abs(candidate.timestamp_sec - midpoint) < Math.abs(nearest.timestamp_sec - midpoint) ? candidate : nearest
  ))
})

function formatTimelineSeconds(value: number) {
  return `${Number.isInteger(value) ? value : value.toFixed(1)} 秒`
}

function percent(value: number) {
  return Math.min(100, Math.max(0, value / props.durationSeconds * 100))
}

function normalizedRange(segment: AnnotationSegment) {
  const rawStart = Number.isFinite(segment.start_seconds) ? segment.start_seconds : 0
  const rawEnd = Number.isFinite(segment.end_seconds) ? segment.end_seconds : rawStart
  return {
    start: Math.min(rawStart, rawEnd),
    end: Math.max(rawStart, rawEnd),
  }
}

function segmentStyle(positioned: { segment: AnnotationSegment; lane: number }) {
  const range = normalizedRange(positioned.segment)
  const start = percent(range.start)
  const end = percent(range.end)
  return {
    top: `${8 + positioned.lane * 48}px`,
    left: `clamp(0px, ${start}%, calc(100% - 40px))`,
    width: `${Math.max(1, end - start)}%`,
  }
}

function keyframeStyle(timestamp: number) {
  const position = percent(timestamp)
  return position >= 100 ? { right: '0' } : { left: `${position}%` }
}

function segmentLabel(segment: AnnotationSegment, index: number) {
  return `选择分段 ${index + 1}，${formatTimelineSeconds(segment.start_seconds)}至 ${formatTimelineSeconds(segment.end_seconds)}，${segment.description}`
}

async function selectAdjacent(index: number, direction: -1 | 1, event: KeyboardEvent) {
  const nextIndex = Math.min(props.segments.length - 1, Math.max(0, index + direction))
  const track = (event.currentTarget as HTMLElement).parentElement
  selectedIndex.value = nextIndex
  await nextTick()
  const buttons = track?.querySelectorAll<HTMLButtonElement>('.segment-timeline__segment')
  buttons?.[nextIndex]?.focus()
}
</script>

<style src="@/styles/segment-timeline.css"></style>
