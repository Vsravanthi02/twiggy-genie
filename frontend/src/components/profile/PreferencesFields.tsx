/** The delivery and dietary fields shared by registration and the profile page (same labels, same validation, same backend values). */
import type { Diet } from '../../types/api'
import { ALLERGENS, CITIES, DIETS } from '../../utils/constants'
import { validateAddress, validateBudget, validateCity } from '../../utils/validation'
import { CheckboxGroup, RadioGroup, SelectField, TextArea, TextField } from '../common/Field'

export interface Preferences {
  city: string
  address: string
  diet: Diet | ''
  allergens: string[]
  budget: string
}
export type PreferenceErrors = Partial<Record<keyof Preferences, string>>

export function validatePreferences(p: Preferences): PreferenceErrors {
  const errors: PreferenceErrors = {}
  const city = validateCity(p.city)
  const address = validateAddress(p.address)
  const budget = validateBudget(p.budget)
  if (city) errors.city = city
  if (address) errors.address = address
  if (!p.diet) errors.diet = 'Choose a dietary preference.'
  if (budget) errors.budget = budget
  return errors
}

export function PreferencesFields({ value, onChange, errors }: { value: Preferences; onChange: (next: Preferences) => void; errors: PreferenceErrors }) {
  const set = <K extends keyof Preferences>(key: K, v: Preferences[K]) => onChange({ ...value, [key]: v })
  return (
    <div className="space-y-4">
      <SelectField label="Delivery city" value={value.city} onChange={(v) => set('city', v)} options={CITIES} placeholder="Choose your city" error={errors.city} autoComplete="address-level2" />
      <TextArea label="Delivery address" value={value.address} onChange={(e) => set('address', e.target.value)} maxLength={500} error={errors.address} autoComplete="street-address" placeholder="House, street, area" />
      <RadioGroup<Diet> legend="Dietary preference" value={value.diet} onChange={(v) => set('diet', v)} options={DIETS} error={errors.diet} />
      <CheckboxGroup legend="Allergies" hint="Genie will never suggest or add a dish that lists these. This uses the restaurant's listed allergens, not a medical guarantee." options={ALLERGENS} value={value.allergens} onChange={(v) => set('allergens', v)} />
      <TextField label="Default budget in rupees (optional)" inputMode="decimal" value={value.budget} onChange={(e) => set('budget', e.target.value)} error={errors.budget} hint="A gentle preference used for warnings; it never blocks an order by itself." placeholder="500" />
    </div>
  )
}

export const emptyPreferences: Preferences = { city: '', address: '', diet: '', allergens: [], budget: '' }
