/**
 * Renders assistant text safely. react-markdown never interprets raw HTML (we also `skipHtml`), images and other rich elements are not in the
 * allow-list, and links are only rendered as links for http(s) URLs, opened in a new tab with noopener/noreferrer. Everything else is plain text.
 */
import ReactMarkdown from 'react-markdown'

const ALLOWED = ['p', 'strong', 'em', 'ul', 'ol', 'li', 'br', 'code', 'pre', 'blockquote', 'a', 'h1', 'h2', 'h3', 'h4']

export function isSafeHttpUrl(href: string | undefined): boolean {
  if (!href) return false
  try {
    const url = new URL(href)
    return url.protocol === 'https:' || url.protocol === 'http:'
  } catch {
    return false
  }
}

export function Markdown({ text }: { text: string }) {
  return (
    <div className="space-y-2 break-words [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5 [&_li]:my-0.5 [&_code]:rounded [&_code]:bg-stone-100 [&_code]:px-1 [&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-stone-100 [&_pre]:p-2 [&_h1]:text-base [&_h1]:font-bold [&_h2]:text-base [&_h2]:font-bold [&_h3]:font-semibold [&_h4]:font-semibold">
      <ReactMarkdown
        skipHtml
        allowedElements={ALLOWED}
        unwrapDisallowed
        urlTransform={(url) => (isSafeHttpUrl(url) ? url : '')}
        components={{
          a: ({ href, children }) =>
            isSafeHttpUrl(href) ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="font-medium text-brand-800 underline">{children}</a>
            ) : (
              <span>{children}</span>
            ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}
