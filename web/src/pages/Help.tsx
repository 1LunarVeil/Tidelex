import { useState } from 'react'
import { HELP_SECTIONS } from '../content/help'

export default function HelpPage() {
  const [active, setActive] = useState(HELP_SECTIONS[0].id)
  const sec = HELP_SECTIONS.find((s) => s.id === active) || HELP_SECTIONS[0]

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>使用教程</h2>
        <span className="sub">离线可读 · 随客户端内置</span>
      </div>
      <div className="card">
        <div className="chips">
          {HELP_SECTIONS.map((s) => (
            <button
              key={s.id}
              className={`chip ${active === s.id ? 'on' : ''}`}
              onClick={() => setActive(s.id)}
            >
              {s.title}
            </button>
          ))}
        </div>
      </div>
      <div className="card">
        <div className="card-title">{sec.title}</div>
        <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.9, fontSize: 14 }}>{sec.body}</div>
      </div>
    </div>
  )
}
