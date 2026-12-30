import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Adjustment, DailyPlan, FocusMode } from '../types'
import { COPY } from '../copy'

interface Props {
  wordbookId: string
  onStart: (mode: 'mixed' | 'review' | 'mistakes', limit?: number, focus?: string) => void
  onOpenSentences: () => void
  onChanged: () => void
}

const MOODS = [
  { v: 1, label: '很累' },
  { v: 2, label: '一般' },
  { v: 3, label: '还行' },
  { v: 4, label: '不错' },
  { v: 5, label: '很好' },
]

const FOCUS_OPTIONS: { value: FocusMode; label: string; desc: string }[] = [
  { value: 'mixed', label: '混合学习', desc: '复习 + 新词 + 听写' },
  { value: 'review', label: '复习巩固', desc: '减少新词，优先到期复习' },
  { value: 'mistakes', label: '错题专项', desc: '暂停新词，主攻错题' },
  { value: 'sentences', label: '长难句强化', desc: '增加长难句翻译练习' },
  { value: 'dictation', label: '听写训练', desc: '新词以听写收尾' },
]

export default function PlanPage({ onStart, onOpenSentences, onChanged }: Props) {
  const [plan, setPlan] = useState<DailyPlan | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [minutes, setMinutes] = useState<number | ''>(60)
  const [mood, setMood] = useState<number | null>(null)
  const [note, setNote] = useState('')
  const [adjustments, setAdjustments] = useState<Adjustment[]>([])
  const [usedToday, setUsedToday] = useState(0)
  const [maxPerDay, setMaxPerDay] = useState(2)
  const [pending, setPending] = useState<Adjustment | null>(null)
  // 手动制定计划
  const [newPerDay, setNewPerDay] = useState<number | ''>(45)
  const [reviewPerDay, setReviewPerDay] = useState<number | ''>(150)
  const [dailyMinutes, setDailyMinutes] = useState<number | ''>(60)
  const [focus, setFocus] = useState<FocusMode>('mixed')
  const [pauseNew, setPauseNew] = useState(false)
  const [formDirty, setFormDirty] = useState(false)
  const loadedOnce = useRef(false)

  const applyPlanToForm = (p: DailyPlan) => {
    setNewPerDay(p.new_per_day)
    setReviewPerDay(p.review_per_day)
    setDailyMinutes(p.available_minutes)
    setFocus(p.focus)
    setPauseNew(Boolean(p.pause_new))
    setFormDirty(false)
  }

  const load = useCallback(async (applyForm = false) => {
    try {
      const [p, a] = await Promise.all([api.planToday(), api.adjustments()])
      setPlan(p)
      // 只在首次加载、保存成功或确认调整后回填表单，避免覆盖未保存输入
      const first = !loadedOnce.current
      if (first || applyForm) {
        applyPlanToForm(p)
        if (p.available_minutes) setMinutes(p.available_minutes)
      }
      loadedOnce.current = true
      setAdjustments(a.items)
      setUsedToday(a.used_today)
      setMaxPerDay(a.max_per_day)
      setPending(a.items.find((x) => x.status === 'pending') || null)
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const saveManual = async () => {
    if (typeof newPerDay !== 'number' || !Number.isFinite(newPerDay) || newPerDay < 0 || newPerDay > 120) {
      setErr('每天新词上限应在 0–120 之间'); return
    }
    if (typeof reviewPerDay !== 'number' || !Number.isFinite(reviewPerDay) || reviewPerDay < 0 || reviewPerDay > 400) {
      setErr('每天复习上限应在 0–400 之间'); return
    }
    if (typeof dailyMinutes !== 'number' || !Number.isFinite(dailyMinutes) || dailyMinutes < 5 || dailyMinutes > 240) {
      setErr('每日可用分钟应在 5–240 之间'); return
    }
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const p = await api.savePlan({
        new_per_day: Math.round(newPerDay),
        review_per_day: Math.round(reviewPerDay),
        daily_minutes: Math.round(dailyMinutes),
        focus,
        pause_new: pauseNew,
      })
      setPlan(p)
      applyPlanToForm(p)
      setMsg('计划已保存，今日任务已按新节奏重新计算。')
      await load(true)
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const submit = async () => {
    if (typeof minutes !== 'number' || !Number.isFinite(minutes) || minutes < 5 || minutes > 600) {
      setErr('今天可用分钟应在 5–600 之间'); return
    }
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const adj = await api.submitFeedback({
        content: note.trim(),
        mood,
        available_minutes: Math.round(minutes),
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
    setErr('')
    try {
      await api.confirmAdjustment(id)
      setMsg('计划已调整并生效')
      setPending(null)
      await load(true)
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const reject = async (id: number) => {
    setBusy(true)
    setErr('')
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
    setErr('')
    try {
      await api.rollbackAdjustment(id)
      setMsg('已撤销此次调整，计划恢复原样')
      // 表单有未保存修改时不回填，避免撤销操作覆盖用户正在编辑的内容
      await load(!formDirty)
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '撤销失败')
    } finally {
      setBusy(false)
    }
  }

  if (!plan) {
    return (
      <div className="page">
        <div className="empty">
          {err ? <div className="alert err">{err}</div> : <><span className="spin" />生成今日计划…</>}
          {err && <button className="btn" onClick={() => load(true)}>重试</button>}
        </div>
      </div>
    )
  }

  const newTask = plan.tasks.find((t) => t.key === 'new')
  const reviewTask = plan.tasks.find((t) => t.key === 'review')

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
            <span className="n">{newTask?.count || 0}</span>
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
              {t.key === 'review' && t.count > 0 && (
                <button
                  className="btn sm"
                  onClick={() => onStart(plan.focus === 'mistakes' && t.label === '复习错题' ? 'mistakes' : 'review')}
                >
                  {plan.focus === 'mistakes' && t.label === '复习错题' ? '开始重练' : '开始复习'}
                </button>
              )}
              {t.key === 'new' && t.count > 0 && (
                <button className="btn sm pri" onClick={() => onStart('mixed')}>开始新词</button>
              )}
              {t.key === 'sentences' && t.count > 0 && (
                <button className="btn sm" onClick={onOpenSentences}>去长难句</button>
              )}
              {t.key === 'dictation' && t.count > 0 && (
                <button className="btn sm" onClick={() => onStart('mixed', undefined, 'dictation')}>去听写</button>
              )}
            </div>
          ))}
        </div>
        {reviewTask && reviewTask.count > 0 && newTask && newTask.count > 0 && (
          <div className="note" style={{ marginTop: 8 }}>也可以直接点「开始今天的练习」混合完成复习与新词。</div>
        )}
        {plan.mistakes && plan.mistakes.wrong_words > 0 && (
          <div style={{ marginTop: 10 }}>
            <button className="btn" onClick={() => onStart('mistakes')}>
              错题专项重练（{plan.mistakes.wrong_words} 个错词）
            </button>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title">手动制定计划</div>
        <div className="note" style={{ marginBottom: 12 }}>
          自己设定每天的新词量、复习量、可用时长和学习重点，保存后立即生效；不受下方签到调整的每日次数限制。
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <div className="field">
            <label>每天新词上限（0–120）</label>
            <input
              type="number"
              min={0}
              max={120}
              value={newPerDay}
              onChange={(e) => { setNewPerDay(e.target.value === '' ? '' : Number(e.target.value)); setFormDirty(true) }}
            />
          </div>
          <div className="field">
            <label>每天复习上限（0–400）</label>
            <input
              type="number"
              min={0}
              max={400}
              value={reviewPerDay}
              onChange={(e) => { setReviewPerDay(e.target.value === '' ? '' : Number(e.target.value)); setFormDirty(true) }}
            />
          </div>
          <div className="field">
            <label>每日可用分钟（5–240）</label>
            <input
              type="number"
              min={5}
              max={240}
              value={dailyMinutes}
              onChange={(e) => { setDailyMinutes(e.target.value === '' ? '' : Number(e.target.value)); setFormDirty(true) }}
            />
          </div>
        </div>
        <div className="field">
          <label>学习重点</label>
          <div className="chips">
            {FOCUS_OPTIONS.map((f) => (
              <button
                key={f.value}
                className={`chip ${focus === f.value ? 'on' : ''}`}
                title={f.desc}
                onClick={() => { setFocus(f.value); setFormDirty(true) }}
              >
                {f.label}
              </button>
            ))}
          </div>
          <div className="note" style={{ marginTop: 4 }}>
            {FOCUS_OPTIONS.find((f) => f.value === focus)?.desc}
          </div>
        </div>
        <div className="row" style={{ alignItems: 'center', marginBottom: 12 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={pauseNew}
              onChange={(e) => { setPauseNew(e.target.checked); setFormDirty(true) }}
              style={{ width: 'auto' }}
            />
            暂停新词（只复习到期词与错题）
          </label>
        </div>
        <button className="btn pri" disabled={busy} onClick={saveManual}>
          {busy ? <><span className="spin" />保存中</> : '保存并应用计划'}
        </button>
        {formDirty && <span className="note" style={{ marginLeft: 10 }}>有未保存的修改</span>}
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
              onChange={(e) => setMinutes(e.target.value === '' ? '' : Number(e.target.value))}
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
                  {a.status === 'applied' ? '已生效' : a.status === 'rolled_back' ? '已撤销' : a.status === 'rejected' ? '已拒绝' : '待确认'}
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
