<template>
  <div class="safe-markdown" v-html="rendered" />
</template>

<script setup lang="ts">
import MarkdownIt from 'markdown-it'
import { computed } from 'vue'

const props = defineProps<{ source: string }>()

const markdown = new MarkdownIt({
  breaks: true,
  html: false,
  linkify: true,
  typographer: false,
})

markdown.validateLink = (url) => {
  const value = url.trim().toLowerCase()
  const scheme = value.match(/^([a-z][a-z0-9+.-]*):/i)?.[1]
  return scheme === undefined || ['http', 'https', 'mailto'].includes(scheme)
}
markdown.disable('image')

const defaultLinkOpen = markdown.renderer.rules.link_open
  ?? ((tokens, index, options, _environment, renderer) => renderer.renderToken(tokens, index, options))

markdown.renderer.rules.link_open = (tokens, index, options, environment, renderer) => {
  const href = String(tokens[index]?.attrGet('href') ?? '')
  if (/^(?:https?:)?\/\//i.test(href)) {
    tokens[index]?.attrSet('target', '_blank')
    tokens[index]?.attrSet('rel', 'noopener noreferrer')
  }
  return defaultLinkOpen(tokens, index, options, environment, renderer)
}

const rendered = computed(() => markdown.render(props.source))
</script>
