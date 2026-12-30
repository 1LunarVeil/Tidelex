import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { ChatMessage } from '../types'

interface Props {
  open: boolean
  context: Record<string, unknown>
  onToggle: () => void
  onOpenSettings?: () => void
}

export default function ChatPanel({ open, context, onToggle, onOpenSettings }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [needsConsent, setNeedsConsent] = useState(false)
  const [consentToken, setConsentToken] = useState('')
  const endRef = useRef<HTMLDivElement>(null)
  const lastContext = useRef<Record<string, unknown>>({})

  lastContext.current = context

  const load = useCallback(async () => {
    try {
      const r = await api.chatHistory(80)
      setMessages(r.items.map((m) => ({
        role: m.role === 'assistant' ? 'ai' : 'user',
        text: m.content,
        engine: m.engine,
      })))
    } catch {
      /* 无历史记录也能用 */
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (open) endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, busy, open])

  const send = async (token = '') => {
    const q = input.trim()
    if (!q || busy) return
    setBusy(true)
    setErr('')
    setInput('')
    setMessages((m) => [...m, { role: 'user', text: q }])
    try {
      const r = await api.chat(q, lastContext.current, token)
      if (r.needs_consent) {
        setNeedsConsent(true)
        setConsentToken(r.consent_token || '')
        setErr(r.text)
        setMessages((m) => m.slice(0, -1))
        setInput(q)
        return
      }
      setMessages((m) => [...m, {
        role: 'ai', text: r.text, engine: r.engine,
      }])
      if (r.engine === 'rule') setErr('当前 AI 不可用，以上为本地规则回复。')
    } catch (e) {
      // 发送失败：撤销乐观气泡并恢复输入，避免“假装已发出去”
      setMessages((m) => m.slice(0, -1))
      setInput(q)
      setErr(e instanceof Error ? e.message : '发送失败')
    } finally {
      setBusy(false)
    }
  }

  const clear = async () => {
    try {
      await api.clearChat()
      setMessages([])
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '清空失败')
    }
  }

  if (!open) {
    return (
      <aside className="chat-col collapsed" aria-label="AI 助教（已折叠）">
        <button className="chat-rail btn sm ghost" onClick={onToggle} title="展开 AI 助教">
          AI 助教
        </button>
      </aside>
    )
  }

  return (
    <aside className="chat-col" aria-label="AI 助教">
      <div className="chat-head">
        <div>
          <strong>AI 助教</strong>
          <div className="note" style={{ fontSize: 11 }}>随页面上下文变化，可随时提问</div>
        </div>
        <div className="row" style={{ flex: 'none', gap: 2 }}>
          <button className="btn sm ghost" onClick={clear}>清空</button>
          <button className="btn sm ghost" onClick={onToggle} title="收起 AI 助教">›</button>
        </div>
      </div>
      <div className="chat-body">
        {messages.length === 0 && (
          <div className="note">
            可以问单词用法、句子结构，或直接描述「这周只有晚上有空」等学习状态，
            我会结合当前页面给出建议。
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`chat-msg ${m.role}`}>
            <div className="bubble">{m.text}</div>
            {m.role === 'ai' && m.engine && (
              <div className="note" style={{ fontSize: 11 }}>{m.engine === 'ai' ? 'AI' : '规则回复'}</div>
            )}
          </div>
        ))}
        {busy && <div className="note"><span className="spin" />思考中…</div>}
        <div ref={endRef} />
      </div>
      {needsConsent && (
        <div className="alert warn" style={{ margin: '0 12px 8px' }}>
          当前对话助教使用云端模型。是否允许把当前页面上下文（词本名、今日进度）发送到云端？
          <div className="row" style={{ marginTop: 8 }}>
            <button
              className="btn sm pri"
              onClick={() => { setNeedsConsent(false); setErr(''); send(consentToken) }}
            >
              允许本次发送
            </button>
            <button className="btn sm" onClick={() => { setNeedsConsent(false); setErr(''); setInput(''); setConsentToken('') }}>
              暂不允许
            </button>
            {onOpenSettings && (
              <button className="btn sm ghost" onClick={onOpenSettings}>去设置</button>
            )}
          </div>
        </div>
      )}
      {err && !needsConsent && <div className="alert warn" style={{ margin: '0 12px 8px' }}>{err}</div>}
      <div className="chat-input">
        <textarea
          rows={2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入问题，Enter 发送，Shift+Enter 换行"
          onKeyDown={(e) => {
            // 中文输入法组合态按 Enter 是在选词，不能当发送
            if (e.nativeEvent.isComposing || e.keyCode === 229) return
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              send('')
            }
          }}
        />
        <button className="btn pri" disabled={busy || !input.trim()} onClick={() => send('')}>
          发送
        </button>
      </div>
    </aside>
  )
}
