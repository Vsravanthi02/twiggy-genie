import { useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import { Banner, Button } from '../components/common/ui'
import { PreferencesFields, validatePreferences, type PreferenceErrors, type Preferences } from '../components/profile/PreferencesFields'
import { useAuth } from '../context/AuthContext'
import type { Diet } from '../types/api'

export function ProfilePage() {
  const { user, updateProfile } = useAuth()
  const [prefs, setPrefs] = useState<Preferences>({ city: user?.city ?? '', address: user?.delivery_address ?? '', diet: user?.diet ?? '', allergens: user?.allergens ?? [], budget: user?.default_budget ?? '' })
  const [errors, setErrors] = useState<PreferenceErrors>({})
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    const found = validatePreferences(prefs)
    setErrors(found)
    if (Object.keys(found).length) return
    setSaving(true)
    setMessage(null)
    try {
      await updateProfile({ city: prefs.city, delivery_address: prefs.address.trim(), diet: prefs.diet as Diet, allergens: prefs.allergens, default_budget: prefs.budget.trim() || null })
      setMessage({ tone: 'success', text: 'Saved. Any order approval waiting from before is no longer valid and will need a fresh preview.' })
    } catch (error) {
      setMessage({ tone: 'error', text: error instanceof ApiError ? error.message : 'Could not save your profile.' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="mx-auto w-full max-w-xl flex-1 overflow-y-auto px-4 py-6">
      <h1 className="text-2xl font-extrabold">Your profile</h1>
      <p className="mb-4 text-sm text-muted">{user?.email}</p>
      <form onSubmit={submit} noValidate className="space-y-4">
        <PreferencesFields value={prefs} onChange={setPrefs} errors={errors} />
        {message && <Banner tone={message.tone}>{message.text}</Banner>}
        <Button type="submit" loading={saving}>Save changes</Button>
      </form>
    </div>
  )
}
