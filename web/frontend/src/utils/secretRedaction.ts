export type JsonPrimitive = string | number | boolean | null
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue }

export const SECRET_MASK = '***'

const SENSITIVE_FIELD_NAMES = new Set([
  'api_key',
  'apikey',
  'authorization',
  'credential',
  'credentials',
  'password',
  'passwd',
  'private_key',
  'pwd',
  'secret',
  'secret_key',
  'token',
])

const SENSITIVE_FIELD_SUFFIXES = [
  '_api_key',
  '_credential',
  '_credentials',
  '_password',
  '_private_key',
  '_secret',
  '_secret_key',
  '_token',
] as const

const TEXT_SECRET_ASSIGNMENT = new RegExp(
  String.raw`((?:api[ _-]?key|credential(?:s)?|password|passwd|private[ _-]?key|pwd|secret|token|[a-z0-9_-]+[ _-](?:api[ _-]?key|credential(?:s)?|password|private[ _-]?key|secret|token))(?:\s+(?:provided|is))?\s*[:=]\s*)(?:Bearer\s+)?[^\s,;}\]]+`,
  'giu',
)
const AUTHORIZATION_CREDENTIAL = /(authorization\s*[:=]\s*)(bearer\s+)?[^\s,;}\]]+/giu
const BEARER_CREDENTIAL = /(bearer\s+)[^\s,;}\]]+/giu
const OPENAI_STYLE_CREDENTIAL = /\bsk-[A-Za-z0-9_-]{8,}\b/gu
const DISPLAY_MASK = /^.{3}\*{3,}.{3}$/su

function normalizeFieldName(field: string): string {
  return field
    .trim()
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[\s-]+/g, '_')
    .toLowerCase()
}

export function isSensitiveField(field: string): boolean {
  const normalized = normalizeFieldName(field)
  return SENSITIVE_FIELD_NAMES.has(normalized)
    || SENSITIVE_FIELD_SUFFIXES.some((suffix) => normalized.endsWith(suffix))
}

export function isMaskedSecret(value: string): boolean {
  if (!value) return false
  return [...value].every((character) => character === '*' || character === '•')
    || DISPLAY_MASK.test(value)
}

export function redactStructuredSecrets(value: JsonValue, field = ''): JsonValue {
  if (field && isSensitiveField(field)) return value ? SECRET_MASK : ''
  if (Array.isArray(value)) return value.map((item) => redactStructuredSecrets(item))
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [key, redactStructuredSecrets(item, key)]),
    )
  }
  return value
}

export function redactSecretText(
  message: string,
  knownSecrets: readonly string[] = [],
): string {
  let redacted = message
  const secrets = [...new Set(knownSecrets)]
    .filter((value) => value.length > 0 && !isMaskedSecret(value))
    .sort((left, right) => right.length - left.length)
  for (const secret of secrets) redacted = redacted.replaceAll(secret, SECRET_MASK)
  return redacted
    .replace(AUTHORIZATION_CREDENTIAL, '$1$2***')
    .replace(BEARER_CREDENTIAL, '$1***')
    .replace(TEXT_SECRET_ASSIGNMENT, '$1***')
    .replace(OPENAI_STYLE_CREDENTIAL, SECRET_MASK)
}
