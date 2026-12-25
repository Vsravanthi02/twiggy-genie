import type { Allergen, Diet } from '../types/api'

/** The six delivery cities present in the dataset (the backend rejects anything else at ordering time). */
export const CITIES = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune'] as const

export const DIETS: { value: Diet; label: string; hint: string }[] = [
  { value: 'veg', label: 'Vegetarian', hint: 'Vegetarian dishes only' },
  { value: 'jain', label: 'Jain', hint: 'Jain-friendly vegetarian dishes only' },
  { value: 'eggetarian', label: 'Eggetarian', hint: 'Vegetarian and egg dishes' },
  { value: 'nonveg', label: 'Non-vegetarian', hint: 'All dishes' },
]

export const ALLERGENS: { value: Allergen; label: string }[] = [
  { value: 'dairy', label: 'Dairy' },
  { value: 'egg', label: 'Egg' },
  { value: 'gluten', label: 'Gluten' },
  { value: 'peanut', label: 'Peanut' },
  { value: 'shellfish', label: 'Shellfish' },
  { value: 'soy', label: 'Soy' },
  { value: 'tree_nut', label: 'Tree nut' },
]

export const dietLabel = (diet: string): string => DIETS.find((d) => d.value === diet)?.label ?? diet
export const allergenLabel = (a: string): string => ALLERGENS.find((x) => x.value === a)?.label ?? a.replace('_', ' ')

export const MAX_MESSAGE_CHARS = 4000
export const MAX_CART_QUANTITY = 50
