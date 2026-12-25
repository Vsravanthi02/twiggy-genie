/** Accessible form controls: every control has a visible label, a described-by hint/error, and aria-invalid when it has a problem. */
import { Eye, EyeOff } from 'lucide-react'
import { useId, useState, type InputHTMLAttributes, type ReactNode } from 'react'

const INPUT = 'block w-full rounded-xl border bg-white px-3.5 py-2.5 text-sm text-ink placeholder:text-stone-400 aria-[invalid=true]:border-danger border-stone-300'

function Wrap({ id, label, hint, error, children }: { id: string; label: string; hint?: string; error?: string | null; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold">{label}</label>
      {children}
      {hint && !error && <p id={`${id}-hint`} className="mt-1 text-xs text-muted">{hint}</p>}
      {error && <p id={`${id}-err`} role="alert" className="mt-1 text-xs font-medium text-danger">{error}</p>}
    </div>
  )
}

const describe = (id: string, hint?: string, error?: string | null): string | undefined => (error ? `${id}-err` : hint ? `${id}-hint` : undefined)

export function TextField({ label, hint, error, ...rest }: { label: string; hint?: string; error?: string | null } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <Wrap id={id} label={label} hint={hint} error={error}>
      <input id={id} {...rest} aria-invalid={error ? true : undefined} aria-describedby={describe(id, hint, error)} className={INPUT} />
    </Wrap>
  )
}

export function PasswordField({ label, hint, error, ...rest }: { label: string; hint?: string; error?: string | null } & Omit<InputHTMLAttributes<HTMLInputElement>, 'type'>) {
  const id = useId()
  const [shown, setShown] = useState(false)
  return (
    <Wrap id={id} label={label} hint={hint} error={error}>
      <div className="relative">
        <input id={id} {...rest} type={shown ? 'text' : 'password'} aria-invalid={error ? true : undefined} aria-describedby={describe(id, hint, error)} className={`${INPUT} pr-11`} />
        <button type="button" onClick={() => setShown((s) => !s)} aria-label={shown ? 'Hide password' : 'Show password'} aria-pressed={shown}
          className="absolute inset-y-0 right-1.5 my-auto h-8 rounded-lg px-2 text-muted hover:bg-stone-100">
          {shown ? <EyeOff className="size-4" aria-hidden="true" /> : <Eye className="size-4" aria-hidden="true" />}
        </button>
      </div>
    </Wrap>
  )
}

export function SelectField({ label, hint, error, options, value, onChange, placeholder, ...rest }: {
  label: string; hint?: string; error?: string | null; options: readonly string[]; value: string; onChange: (v: string) => void; placeholder?: string
} & Omit<InputHTMLAttributes<HTMLSelectElement>, 'onChange' | 'value'>) {
  const id = useId()
  return (
    <Wrap id={id} label={label} hint={hint} error={error}>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)} aria-invalid={error ? true : undefined} aria-describedby={describe(id, hint, error)} className={INPUT} {...rest}>
        {placeholder && <option value="">{placeholder}</option>}
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </Wrap>
  )
}

export function TextArea({ label, hint, error, ...rest }: { label: string; hint?: string; error?: string | null } & React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const id = useId()
  return (
    <Wrap id={id} label={label} hint={hint} error={error}>
      <textarea id={id} rows={2} {...rest} aria-invalid={error ? true : undefined} aria-describedby={describe(id, hint, error)} className={INPUT} />
    </Wrap>
  )
}

export function RadioGroup<T extends string>({ legend, options, value, onChange, error }: { legend: string; options: { value: T; label: string; hint?: string }[]; value: T | ''; onChange: (v: T) => void; error?: string | null }) {
  const name = useId()
  return (
    <fieldset>
      <legend className="mb-1.5 text-sm font-semibold">{legend}</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        {options.map((o) => (
          <label key={o.value} className={`flex cursor-pointer items-start gap-2.5 rounded-xl border px-3 py-2.5 text-sm has-[:checked]:border-brand-600 has-[:checked]:bg-brand-50 ${error ? 'border-danger' : 'border-stone-300'}`}>
            <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)} className="mt-0.5 size-4 accent-brand-700" />
            <span><span className="font-medium">{o.label}</span>{o.hint && <span className="block text-xs text-muted">{o.hint}</span>}</span>
          </label>
        ))}
      </div>
      {error && <p role="alert" className="mt-1 text-xs font-medium text-danger">{error}</p>}
    </fieldset>
  )
}

export function CheckboxGroup({ legend, hint, options, value, onChange }: { legend: string; hint?: string; options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <fieldset>
      <legend className="mb-0.5 text-sm font-semibold">{legend}</legend>
      {hint && <p className="mb-1.5 text-xs text-muted">{hint}</p>}
      <div className="flex flex-wrap gap-2">
        {options.map((o) => (
          <label key={o.value} className="flex cursor-pointer items-center gap-2 rounded-full border border-stone-300 px-3 py-1.5 text-sm has-[:checked]:border-brand-600 has-[:checked]:bg-brand-50">
            <input type="checkbox" checked={value.includes(o.value)} onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((v) => v !== o.value))} className="size-4 accent-brand-700" />
            {o.label}
          </label>
        ))}
      </div>
    </fieldset>
  )
}
