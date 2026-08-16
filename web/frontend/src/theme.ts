import type { GlobalThemeOverrides } from 'naive-ui'

const palette = {
  canvas: '#0B0C0E',
  surfacePrimary: '#111317',
  surfaceSecondary: '#171A1F',
  surfaceSubtle: '#1D2026',
  textPrimary: '#F0EFEA',
  textSecondary: '#C4C6CA',
  textMuted: '#969BA4',
  border: '#2A2E35',
  borderSubtle: '#23272E',
  accent: '#C99A52',
  accentHover: '#D8AA63',
  accentPressed: '#B98A45',
  accentStrong: '#E5BD7F',
  accentInk: '#17130D',
  success: '#67B58A',
  warning: '#D4A75E',
  error: '#D97878',
  processing: '#7F9FC9',
} as const

const overlayShadows = {
  low: '0 2px 8px rgb(3 4 6 / 0.24), 0 12px 32px rgb(12 16 24 / 0.24)',
  medium: '0 4px 12px rgb(3 4 6 / 0.28), 0 18px 48px rgb(12 16 24 / 0.32)',
  high: '0 6px 16px rgb(3 4 6 / 0.32), 0 24px 64px rgb(12 16 24 / 0.4)',
} as const

const themeCssVariables: Record<`--${string}`, string> = {
  '--color-canvas': palette.canvas,
  '--color-surface-primary': palette.surfacePrimary,
  '--color-surface-secondary': palette.surfaceSecondary,
  '--color-surface-subtle': palette.surfaceSubtle,
  '--color-text-primary': palette.textPrimary,
  '--color-text-secondary': palette.textSecondary,
  '--color-text-muted': palette.textMuted,
  '--color-border': palette.border,
  '--color-border-subtle': palette.borderSubtle,
  '--color-accent': palette.accent,
  '--color-accent-hover': palette.accentHover,
  '--color-accent-pressed': palette.accentPressed,
  '--color-accent-strong': palette.accentStrong,
  '--color-accent-ink': palette.accentInk,
  '--color-success': palette.success,
  '--color-warning': palette.warning,
  '--color-error': palette.error,
  '--color-processing': palette.processing,
  '--shadow-overlay-low': overlayShadows.low,
  '--shadow-overlay-medium': overlayShadows.medium,
  '--shadow-overlay-high': overlayShadows.high,
}

export function installThemeTokens(root: HTMLElement = document.documentElement) {
  for (const [name, value] of Object.entries(themeCssVariables)) {
    root.style.setProperty(name, value)
  }
}

export const themeOverrides: GlobalThemeOverrides = {
  common: {
    bodyColor: palette.canvas,
    cardColor: palette.surfacePrimary,
    modalColor: palette.surfaceSecondary,
    popoverColor: palette.surfaceSecondary,
    primaryColor: palette.accent,
    primaryColorHover: palette.accentHover,
    primaryColorPressed: palette.accentPressed,
    primaryColorSuppl: palette.accent,
    textColorBase: palette.textPrimary,
    textColor1: palette.textPrimary,
    textColor2: palette.textSecondary,
    textColor3: palette.textMuted,
    borderColor: palette.border,
    dividerColor: palette.borderSubtle,
    borderRadius: '8px',
    borderRadiusSmall: '8px',
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif",
    fontFamilyMono: "'SFMono-Regular', Consolas, 'Liberation Mono', monospace",
    boxShadow1: overlayShadows.low,
    boxShadow2: overlayShadows.medium,
    boxShadow3: overlayShadows.high,
  },
  Button: {
    borderRadiusMedium: '8px',
    textColorPrimary: palette.accentInk,
  },
  Drawer: { color: palette.surfacePrimary },
}
