/** Login and registration. Only what the backend supports: email + password. No social login, OTP or password reset exists, so none is shown. */
import { type FormEvent, type ReactNode, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ApiError } from '../api/client'
import { Banner, Button, Logo } from '../components/common/ui'
import { PasswordField, TextField } from '../components/common/Field'
import { emptyPreferences, PreferencesFields, validatePreferences, type PreferenceErrors, type Preferences } from '../components/profile/PreferencesFields'
import { useAuth } from '../context/AuthContext'
import { validateEmail, validatePassword } from '../utils/validation'
import type { Diet } from '../types/api'

function AuthLayout({ title, subtitle, children, footer }: { title: string; subtitle: string; children: ReactNode; footer: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-lg flex-col justify-center px-4 py-8">
      <div className="mb-6 flex flex-col items-center text-center">
        <Logo size={44} />
        <p className="mt-2 text-sm text-muted">Your cravings. One conversation away.</p>
      </div>
      <div className="rounded-2xl border border-line bg-white p-5 shadow-sm sm:p-7">
        <h1 className="text-xl font-bold">{title}</h1>
        <p className="mb-5 mt-1 text-sm text-muted">{subtitle}</p>
        {children}
      </div>
      <p className="mt-5 text-center text-sm text-muted">{footer}</p>
    </main>
  )
}

const errorText = (e: unknown): string => (e instanceof ApiError ? e.message : 'Something went wrong. Please try again.')

export function LoginPage() {
  const { login, notice, clearNotice } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<{ email?: string; password?: string }>({})
  const [serverError, setServerError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    if (submitting) return
    const next = { email: validateEmail(email) ?? undefined, password: password ? undefined : 'Enter your password.' }
    setErrors(next)
    setServerError(null)
    if (next.email || next.password) return
    setSubmitting(true)
    try {
      await login(email.trim(), password)
      clearNotice()
      navigate('/', { replace: true })
    } catch (error) {
      setServerError(errorText(error))
      setSubmitting(false)
    }
  }

  return (
    <AuthLayout title="Welcome back" subtitle="Sign in to keep ordering with Genie." footer={<>New to Twiggy Genie? <Link to="/register" className="font-semibold text-brand-800 underline">Create an account</Link></>}>
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        {notice && <Banner tone="warning">{notice}</Banner>}
        {serverError && <Banner tone="error">{serverError}</Banner>}
        <TextField label="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} error={errors.email} />
        <PasswordField label="Password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} error={errors.password} />
        <Button type="submit" className="w-full" loading={submitting}>Sign in</Button>
      </form>
    </AuthLayout>
  )
}

export function RegisterPage() {
  const { register } = useAuth()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [prefs, setPrefs] = useState<Preferences>(emptyPreferences)
  const [errors, setErrors] = useState<{ email?: string; password?: string } & PreferenceErrors>({})
  const [serverError, setServerError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    if (submitting) return
    const next = { email: validateEmail(email) ?? undefined, password: validatePassword(password) ?? undefined, ...validatePreferences(prefs) }
    setErrors(next)
    setServerError(null)
    if (Object.values(next).some(Boolean)) return
    setSubmitting(true)
    try {
      await register({
        email: email.trim(), password, delivery_address: prefs.address.trim(), city: prefs.city, diet: prefs.diet as Diet, allergens: prefs.allergens,
        default_budget: prefs.budget.trim() ? prefs.budget.trim() : null,
      })
      navigate('/', { replace: true })
    } catch (error) {
      if (error instanceof ApiError && Object.keys(error.fields).length) {
        const map: Record<string, keyof typeof errors> = { email: 'email', password: 'password', city: 'city', delivery_address: 'address', diet: 'diet', default_budget: 'budget' }
        const mapped: typeof errors = {}
        for (const [k, v] of Object.entries(error.fields)) if (map[k]) mapped[map[k] as 'email'] = v
        setErrors(mapped)
      }
      setServerError(errorText(error))
      setSubmitting(false)
    }
  }

  return (
    <AuthLayout title="Create your account" subtitle="Tell Genie how you eat so every suggestion fits." footer={<>Already have an account? <Link to="/login" className="font-semibold text-brand-800 underline">Sign in</Link></>}>
      <form onSubmit={onSubmit} noValidate className="space-y-4">
        {serverError && <Banner tone="error">{serverError}</Banner>}
        <TextField label="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} error={errors.email} />
        <PasswordField label="Password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} error={errors.password} hint="8 to 128 characters." />
        <PreferencesFields value={prefs} onChange={setPrefs} errors={errors} />
        <Button type="submit" className="w-full" loading={submitting}>Create account</Button>
      </form>
    </AuthLayout>
  )
}
