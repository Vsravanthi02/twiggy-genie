import { Sparkles } from 'lucide-react'
import { Logo } from '../common/ui'

export const STARTER_PROMPTS = [
  'Find a vegetarian biryani under ₹300',
  'Show me paneer dishes near me',
  'What is in my cart?',
  'Track my latest order',
]

export function Welcome({ city, onPick, disabled }: { city: string | null; onPick: (text: string) => void; disabled: boolean }) {
  return (
    <div className="mx-auto flex max-w-xl flex-col items-center px-4 py-10 text-center">
      <Logo size={56} withWordmark={false} />
      <h2 className="mt-4 text-2xl font-extrabold tracking-tight">What are you craving?</h2>
      <p className="mt-1 text-muted">
        Tell Genie in plain words{city ? ` and it will search restaurants in ${city}` : ''}, build your cart, and ask for your approval before anything is ordered.
      </p>
      <ul className="mt-6 grid w-full gap-2 sm:grid-cols-2" aria-label="Try asking">
        {STARTER_PROMPTS.map((p) => (
          <li key={p}>
            <button type="button" disabled={disabled} onClick={() => onPick(p)} className="flex min-h-12 w-full items-center gap-2 rounded-xl border border-line bg-white px-3.5 py-2.5 text-left text-sm font-medium hover:bg-brand-50 disabled:opacity-50">
              <Sparkles className="size-4 shrink-0 text-brand-700" aria-hidden="true" />{p}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
