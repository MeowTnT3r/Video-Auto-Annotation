import type {
  ScriptMatchCandidate,
  StoryboardQueryGroup,
} from '@/stores/scriptMatch'
import type { GroupedKnowledgeSearchResult } from '@/types'
import { formatTimeRange } from '@/utils/presentation'

const FEATURED_CANDIDATE_LIMIT = 3

export interface ScriptCandidateCard {
  result: GroupedKnowledgeSearchResult
  recommendationReason: string
}

export interface DuplicateScriptCandidate extends ScriptCandidateCard {
  featuredQuery: string
}

export interface ScriptCandidatePresentation {
  featured: ScriptCandidateCard[]
  duplicates: DuplicateScriptCandidate[]
}

interface RankedCandidate {
  candidate: ScriptMatchCandidate
  groupIndex: number
  candidateIndex: number
  availability: number
}

function hasExactSegmentRange(candidate: ScriptMatchCandidate) {
  return typeof candidate.start_seconds === 'number'
    && typeof candidate.end_seconds === 'number'
    && candidate.end_seconds > candidate.start_seconds
}

function candidateAvailability(candidate: ScriptMatchCandidate) {
  let score = 0
  if (candidate.file_name.trim()) score += 1
  if (candidate.segment_description?.trim()) score += 1
  if (hasExactSegmentRange(candidate)) score += 2
  return score
}

function recommendationReason(candidate: ScriptMatchCandidate) {
  const availability = hasExactSegmentRange(candidate)
    ? `命中分段 ${formatTimeRange(candidate.start_seconds, candidate.end_seconds)}，可直接定位使用`
    : '未提供完整分段时间，使用前需确认定位'
  return `相关度 ${candidate.relevance}；${availability}`
}

function candidateCard(
  candidate: ScriptMatchCandidate,
  hits: ScriptMatchCandidate[] = [candidate],
): ScriptCandidateCard {
  return {
    result: {
      annotationId: candidate.annotation_id,
      fileName: candidate.file_name,
      relevance: candidate.relevance,
      sources: Array.from(new Set(hits.flatMap((hit) => hit.sources))),
      hits,
    },
    recommendationReason: recommendationReason(candidate),
  }
}

export function buildScriptCandidatePresentations(groups: StoryboardQueryGroup[]) {
  const rankedCandidates: RankedCandidate[] = groups.flatMap((group, groupIndex) =>
    group.results.map((candidate, candidateIndex) => ({
      candidate,
      groupIndex,
      candidateIndex,
      availability: candidateAvailability(candidate),
    })))

  rankedCandidates.sort((left, right) =>
    right.candidate.relevance - left.candidate.relevance
    || right.availability - left.availability
    || left.groupIndex - right.groupIndex
    || left.candidateIndex - right.candidateIndex)

  const featuredByGroup = new Map<number, RankedCandidate[]>()
  const featuredGroupByRecord = new Map<number, number>()
  for (const ranked of rankedCandidates) {
    const featured = featuredByGroup.get(ranked.groupIndex) ?? []
    if (featured.length >= FEATURED_CANDIDATE_LIMIT) continue
    if (featuredGroupByRecord.has(ranked.candidate.annotation_id)) continue
    featured.push(ranked)
    featuredByGroup.set(ranked.groupIndex, featured)
    featuredGroupByRecord.set(ranked.candidate.annotation_id, ranked.groupIndex)
  }

  const presentations = new Map<string, ScriptCandidatePresentation>()
  groups.forEach((group, groupIndex) => {
    const duplicates: DuplicateScriptCandidate[] = []
    const duplicateRecordIds = new Set<number>()
    for (const candidate of group.results) {
      const featuredGroupIndex = featuredGroupByRecord.get(candidate.annotation_id)
      if (featuredGroupIndex === undefined
        || featuredGroupIndex === groupIndex
        || duplicateRecordIds.has(candidate.annotation_id)) continue
      duplicates.push({
        ...candidateCard(candidate),
        featuredQuery: groups[featuredGroupIndex]?.query ?? group.query,
      })
      duplicateRecordIds.add(candidate.annotation_id)
    }
    presentations.set(group.query, {
      featured: (featuredByGroup.get(groupIndex) ?? []).map((ranked) => candidateCard(
        ranked.candidate,
        group.results.filter((candidate) =>
          candidate.annotation_id === ranked.candidate.annotation_id),
      )),
      duplicates,
    })
  })
  return presentations
}
