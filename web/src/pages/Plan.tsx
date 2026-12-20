import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { DailyPlan } from '../types'
import { COPY } from '../copy'

interface Props {
  wordbookId: string
  onStart: (mode: 'mixed' | 'review' | 'mistakes', limit?: number) => void
  onChanged: () => void
}

const MOODS = [
  { v: 1, label: '很累' },
  { v: 2, label: '一般' },
  { v: 3, label: '还行' },
  { v: 4, label: '不错' },
  { v: 5, label: '很好' },
]

export default function PlanPage({ onStart, onChanged }: Props) {
  const [plan, setPlan] = useState<DailyPlan | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [minutes, setMinutes] = useState(60)
  const [mood, setMood] = useState<number | null>(null)
  const [note, setNote] = useState('')
  const [adjustments, setAdjustments] = useState<import('../types').Adjustment[]>([])
  const [usedToday, setUsedToday] = useState(0)
  const [maxPerDay, setMaxPerDay] = useState(2)
  const [pending, setPending] = useState<import('../types').Adjustment | null>(null)

  const load = useCallback(async () => {
    try {
      const [p, a] = await Promise.all([api.planToday(), api.adjustments()])
      setPlan(p)
      if (p.available_minutes) setMinutes(p.available_minutes)
      setAdjustments(a.items)
      setUsedToday(a.used_today)
      setMaxPerDay(a.max_per_day)
      setPending(a.items.find((x) => x.status === 'pending') || null)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const submit = async () => {
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const adj = await api.submitFeedback({
        content: note.trim(),
        mood,
        available_minutes: minutes,
        source: 'checkin',
      })
      if (adj.need_adjust === false) {
        setMsg('已记录今日状态。当前节奏合适，无需调整。')
        setPending(null)
      } else {
        setPending(adj)
      }
      setNote('')
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '提交失败')
    } finally {
      setBusy(false)
    }
  }

  const confirm = async (id: number) => {
    setBusy(true)
    try {
      await api.confirmAdjustment(id)
      setMsg('计划已调整并生效')
      setPending(null)
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const reject = async (id: number) => {
    setBusy(true)
    try {
      await api.rejectAdjustment(id)
      setPending(null)
      await load()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const rollback = async (id: number) => {
    setBusy(true)
    try {
      await api.rollbackAdjustment(id)
      setMsg('已撤销此次调整，计划恢复原样')
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '撤销失败')
    } finally {
      setBusy(false)
    }
  }

  if (!plan) {
    return <div className="page"><div className="empty"><span className="spin" />生成今日计划…</div></div>
  }

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>{COPY.labels.dailyPlan}</h2>
        <span className="sub">{plan.date} · {plan.focus_label} · 预计 {plan.total_minutes} 分钟</span>
      </div>

      {err && <div className="alert err">{err}</div>}
      {msg && <div className="alert ok">{msg}</div>}

      <div className="card">
        <div className="grid-4">
          <div className="metric">
            <span className="n">{plan.due}</span>
            <span className="l">到期复习</span>
          </div>
          <div className="metric">
            <span className="n">{plan.tasks.reduce((s, t) => s + (t.key === 'new' ? t.count : 0), 0)}</span>
            <span className="l">今日新词</span>
          </div>
          <div className="metric">
            <span className="n">{plan.available_minutes}</span>
            <span className="l">可用分钟</span>
          </div>
          <div className="metric">
            <span className="n">{plan.streak}</span>
            <span className="l">连续天数</span>
          </div>
        </div>
        <div className="note" style={{ marginTop: 10 }}>
          {plan.reason}
          {plan.pause_new && ' · 已暂停新词'}
        </div>
      </div>

      <div className="card">
        <div className="card-title">今日任务</div>
        <div className="list">
          {plan.tasks.map((t) => (
            <div className="list-item" key={t.key}>
              <span className="w" style={{ minWidth: 110 }}>{t.label}</span>
              <span className="m">
                {t.count} {t.unit} · 约 {t.estimate_min} 分钟
              </span>
              {t.key === 'review' && (
                <button className="btn sm" onClick={() => onStart('review')}>开始</button>
              )}
              {t.key === 'new' && (
                <button className="btn sm pri" onClick={() => onStart('mixed')}>开始</button>
              )}
              {t.key === 'sentences' && (
                <a className="btn sm" href="#sentences" onClick={(e) => { e.preventDefault(); onStart('mixed') }}>
                  去长难句
                </a>
              )}
              {t.key === 'dictation' && (
                <button className="btn sm" onClick={() => onStart('mixed')}>去听写</button>
              )}
            </div>
          ))}
        </div>
        {plan.mistakes && plan.mistakes.wrong_words > 0 && (
          <div style={{ marginTop: 10 }}>
            <button className="btn" onClick={() => onStart('mistakes')}>
              错题专项重练（{plan.mistakes.wrong_words} 个错词）
            </button>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title">{COPY.labels.checkin}</div>
        <div className="note" style={{ marginBottom: 10 }}>
          告诉系统今天的状态与可用时间，系统会给出计划调整建议，确认后才会生效。
          （今日已调整 {usedToday}/{maxPerDay} 次）
        </div>
        <div className="row" style={{ marginBottom: 10 }}>
          <div className="field">
            <label>今天可用分钟</label>
            <input
              type="number"
              min={5}
              max={600}
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label>状态</label>
            <div className="chips">
              {MOODS.map((m) => (
                <button
                  key={m.v}
                  className={`chip ${mood === m.v ? 'on' : ''}`}
                  onClick={() => setMood(m.v)}
                >
                  {m.label}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="field">
          <label>备注（可选）：例如今晚只有半小时、阅读总错一半</label>
          <textarea
            rows={2}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="直接描述卡点或状态变化…"
          />
        </div>
        <button className="btn pri" disabled={busy} onClick={submit}>
          {busy ? <><span className="spin" />分析中</> : '提交并获取调整建议'}
        </button>
      </div>

      {pending && pending.changes && pending.changes.length > 0 && (
        <div className="card" style={{ borderColor: 'var(--accent-line)' }}>
          <div className="card-title">{COPY.labels.adjustment}</div>
          <div className="note" style={{ marginBottom: 10 }}>
            来源：{pending.engine === 'ai' ? `AI（${pending.model || '模型'}）` : '规则引擎'} · {pending.reason}
          </div>
          <div className="list">
            {pending.changes.map((c) => (
              <div className="list-item" key={c.key}>
                <span className="w" style={{ minWidth: 120 }}>{c.label}</span>
                <span className="m">
                  <span style={{ color: 'var(--muted)' }}>{String(c.before)}</span>
                  {' → '}
                  <strong style={{ color: 'var(--accent-dark)' }}>{String(c.after)}</strong>
                </span>
              </div>
            ))}
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn pri" disabled={busy} onClick={() => confirm(pending.id)}>
              确认并生效
            </button>
            <button className="btn" disabled={busy} onClick={() => reject(pending.id)}>
              {COPY.actions.reject}
            </button>
          </div>
        </div>
      )}

      {adjustments.length > 0 && (
        <div className="card">
          <div className="card-title">调整历史</div>
          <div className="list">
            {adjustments.map((a) => (
              <div className="list-item" key={a.id} style={{ flexWrap: 'wrap' }}>
                <span className="w" style={{ minWidth: 90 }}>{a.date}</span>
                <span className="m" style={{ whiteSpace: 'normal' }}>{a.reason || '—'}</span>
                <span className={`tag ${a.status === 'applied' ? '' : a.status === 'rolled_back' ? 'grey' : a.status === 'rejected' ? 'red' : 'blue'}`}>
                  {a.status}
                </span>
                {a.status === 'applied' && (
                  <button className="btn sm" disabled={busy} onClick={() => rollback(a.id)}>
                    {COPY.actions.rollback}
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
