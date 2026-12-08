import { PERSONA_SECTIONS, type SectionChange } from './diff'
import type { PersonaSixSections } from './types'

function readable(value: unknown): string {
  if (value === null || value === undefined || value === '') return '（空）'
  if (Array.isArray(value)) {
    if (!value.length) return '（空）'
    return value.map((item) => typeof item === 'string' ? item : JSON.stringify(item)).join('；')
  }
  if (typeof value === 'object') {
    const rows = Object.entries(value as Record<string, unknown>)
      .map(([key, item]) => `${key}: ${readable(item)}`)
    return rows.length ? rows.join('；') : '（空）'
  }
  return String(value)
}

export default function PersonaSections({
  sections,
  changes,
}: {
  sections: PersonaSixSections
  changes: SectionChange[]
}) {
  return (
    <div className="persona-sections">
      {PERSONA_SECTIONS.map((section) => {
        const change = changes.find((item) => item.key === section.key)
        return (
          <a
            className={`persona-section ${change?.changed ? 'changed' : ''}`}
            key={section.key}
            href={`#persona-${section.anchor}`}
            onClick={(event) => {
              event.preventDefault()
              document.getElementById(`persona-${section.anchor}`)?.scrollIntoView({
                behavior: 'smooth',
                block: 'center',
              })
            }}
          >
            <span className="persona-section-label">
              {section.label}
              {change?.changed && <b>{change.count} 项变更</b>}
            </span>
            <span>{readable(sections?.[section.key])}</span>
          </a>
        )
      })}
    </div>
  )
}
