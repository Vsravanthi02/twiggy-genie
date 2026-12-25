/** Small shared building blocks: logo, button, spinner, banner, badge. Kept together because each is only a few lines. */
import { AlertTriangle, CheckCircle2, Info, Loader2, XCircle } from 'lucide-react'
import type { ButtonHTMLAttributes, ReactNode } from 'react'

export function Logo({ size = 32, withWordmark = true }: { size?: number; withWordmark?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2.5">
      <svg width={size} height={size} viewBox="0 0 64 64" role="img" aria-label="Twiggy Genie logo">
        <rect width="64" height="64" rx="16" fill="#F97316" />
        <path d="M32 52V30" stroke="#171717" strokeWidth="4" strokeLinecap="round" />
        <path d="M32 38c-9 0-14-5-14-13 9 0 14 5 14 13Z" fill="#171717" />
        <path d="M32 30c0-8 5-13 14-13 0 8-5 13-14 13Z" fill="#FFF7ED" />
        <path d="M49 8l1.6 3.4L54 13l-3.4 1.6L49 18l-1.6-3.4L44 13l3.4-1.6Z" fill="#FFF7ED" />
      </svg>
      {withWordmark && <span className="text-lg font-extrabold tracking-tight text-ink">Twiggy <span className="text-brand-700">Genie</span></span>}
    </span>
  )
}

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'
const VARIANTS: Record<Variant, string> = {
  primary: 'bg-brand-500 text-ink hover:bg-brand-400 active:bg-brand-600 disabled:bg-brand-200 disabled:text-ink/60',
  secondary: 'bg-white text-ink border border-line hover:bg-brand-50 disabled:text-ink/50',
  ghost: 'bg-transparent text-ink hover:bg-brand-100 disabled:text-ink/40',
  danger: 'bg-white text-danger border border-danger/40 hover:bg-red-50 disabled:text-danger/50',
}

export function Button({ variant = 'primary', loading = false, className = '', children, disabled, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean }) {
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors disabled:cursor-not-allowed ${VARIANTS[variant]} ${className}`}
    >
      {loading && <Loader2 className="size-4 animate-spin" aria-hidden="true" />}
      {children}
    </button>
  )
}

export const Spinner = ({ label = 'Loading' }: { label?: string }) => (
  <span role="status" className="inline-flex items-center gap-2 text-sm text-muted">
    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
    <span>{label}</span>
  </span>
)

type Tone = 'info' | 'success' | 'warning' | 'error'
const TONES: Record<Tone, { box: string; icon: ReactNode }> = {
  info: { box: 'border-sky-200 bg-sky-50 text-sky-950', icon: <Info className="size-5 shrink-0 text-sky-700" aria-hidden="true" /> },
  success: { box: 'border-green-200 bg-green-50 text-green-950', icon: <CheckCircle2 className="size-5 shrink-0 text-success" aria-hidden="true" /> },
  warning: { box: 'border-amber-300 bg-amber-50 text-amber-950', icon: <AlertTriangle className="size-5 shrink-0 text-warning" aria-hidden="true" /> },
  error: { box: 'border-red-200 bg-red-50 text-red-950', icon: <XCircle className="size-5 shrink-0 text-danger" aria-hidden="true" /> },
}

/** Icon + text, so meaning never depends on colour alone. Errors use role=alert; the rest are polite status messages. */
export function Banner({ tone = 'info', title, children, action, className = '' }: { tone?: Tone; title?: string; children?: ReactNode; action?: ReactNode; className?: string }) {
  const t = TONES[tone]
  return (
    <div role={tone === 'error' ? 'alert' : 'status'} className={`flex items-start gap-3 rounded-xl border px-3.5 py-3 text-sm ${t.box} ${className}`}>
      {t.icon}
      <div className="min-w-0 flex-1">
        {title && <p className="font-semibold">{title}</p>}
        {children && <div className={title ? 'mt-0.5' : ''}>{children}</div>}
      </div>
      {action}
    </div>
  )
}

export const Badge = ({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'brand' | 'success' | 'warning' | 'danger' }) => {
  const tones = { neutral: 'bg-stone-100 text-stone-800', brand: 'bg-brand-100 text-brand-800', success: 'bg-green-100 text-green-900', warning: 'bg-amber-100 text-amber-900', danger: 'bg-red-100 text-red-900' }
  return <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>
}
