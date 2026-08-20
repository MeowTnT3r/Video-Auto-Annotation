import { describe, expect, it } from 'vitest'

import {
  isMaskedSecret,
  isSensitiveField,
  redactSecretText,
  redactStructuredSecrets,
} from '@/utils/secretRedaction'

const SENTINEL = 'sentinel-secret-do-not-leak'

describe('共享凭据脱敏边界', () => {
  it('识别已知、大小写变体和 Provider 扩展凭据字段', () => {
    for (const field of [
      'api_key',
      'API-Key',
      'apiKey',
      'Authorization',
      'client_secret',
      'secretKey',
      'accessToken',
      'provider_password',
      'private_key',
    ]) {
      expect(isSensitiveField(field), field).toBe(true)
    }
    for (const field of ['model', 'model_name', 'base_url', 'endpoint', 'max_tokens']) {
      expect(isSensitiveField(field), field).toBe(false)
    }
  })

  it('递归脱敏嵌套配置并保留普通值和非字符串类型', () => {
    const redacted = redactStructuredSecrets({
      model: 'vision-primary',
      base_url: 'https://provider.example/v1',
      enabled: true,
      retries: 3,
      nullable: null,
      nested: {
        clientSecret: SENTINEL,
        variants: [{ access_token: SENTINEL }, 'plain'],
      },
    })

    expect(JSON.stringify(redacted)).not.toContain(SENTINEL)
    expect(redacted).toEqual({
      model: 'vision-primary',
      base_url: 'https://provider.example/v1',
      enabled: true,
      retries: 3,
      nullable: null,
      nested: {
        clientSecret: '***',
        variants: [{ access_token: '***' }, 'plain'],
      },
    })
  })

  it('脱敏错误文本中的显式凭据、Bearer 值和超长哨兵值', () => {
    const longSecret = `${SENTINEL}-${'x'.repeat(20_000)}`
    const result = redactSecretText(
      `client_secret=${longSecret} Authorization: Bearer ${SENTINEL} model=vision-primary`,
      [longSecret, SENTINEL],
    )

    expect(result).not.toContain(SENTINEL)
    expect(result).toContain('client_secret=***')
    expect(result).toContain('Authorization: Bearer ***')
    expect(result).toContain('model=vision-primary')
  })

  it('空值、非法 Unicode 和掩码识别均安全且确定', () => {
    expect(redactSecretText('', [])).toBe('')
    expect(redactSecretText(`token=bad\uD800value`, [])).toBe('token=***')
    expect(isMaskedSecret('***')).toBe(true)
    expect(isMaskedSecret('abc******xyz')).toBe(true)
    expect(isMaskedSecret(SENTINEL)).toBe(false)
  })
})
