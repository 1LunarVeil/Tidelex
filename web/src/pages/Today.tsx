import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { DailyPlan, Today as TodayData } from '../types'
import { pct } from '../lib'
import { COPY } from '../copy'

interface Props {
  onStart: () => void
  onOpenWordbank: (build?: boolean) => void
  onOpenPlan: () => void
  wordbookId: string
  wordbookName: string
  hasWordbooks: boolean
}

export default function TodayPage({ onStart, onOpenWordbank, onOpenPlan, wordbookId, wordbookName, hasWordbooks }: Props) {
  const [data, setData] = useState<TodayData | null>(null)
  const [plan, setPlan] = useState<DailyPlan | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    try {
      setError('')
      const [d, p] = await Promise.all([api.today(wordbookId), api.planToday()])
      setData(d)
      setPlan(p)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }, [wordbookId])

  useEffect(() => {
    load()
  }, [load])

  if (loading) {
    return (
      <div className="page">
        <div className="empty"><span className="spin" />读取进度…</div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="page">
        <div className="alert err">{error}</div>
        <button className="btn" onClick={load}>重试</button>
      </div>
    )
  }

  if (!data) return null

  // 首启空词库：直接给「在线词本」「导入词表」「下载 ECDICT 并构建」入口
  if (data.total === 0 && (!hasWordbooks || !data.wordbook_exists)) {
    return (
      <div className="page fade-in">
        <div className="page-head">
          <h2>{COPY.nav.today}</h2>
          <span className="sub">{COPY.tagline}</span>
        </div>
        <div className="card">
          <div className="empty">
            <div className="big">{COPY.labels.emptyWordbookTitle}</div>
            <div>{COPY.labels.emptyWordbookHint}</div>
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn pri block" onClick={() => onOpenWordbank(false)}>
              在线词本 / 导入词表
            </button>
            <button className="btn block" onClick={() => onOpenWordbank(true)}>
              {COPY.labels.buildWordbook}
            </button>
          </div>
          <div className="note" style={{ marginTop: 12 }}>
            词库全部保存在本机数据目录；在线词本（四级 / 六级 / 考研 / 雅思 / 托福 / GRE）联网即可一键下载；
            也可以粘贴或上传自己的词表（txt / csv / xlsx / json），或下载 ECDICT（约 200MB）在本地构建。
          </div>
        </div>
      </div>
    )
  }

  const noWork = data.total === 0
  const todayNew = data.today_new ?? Math.min(data.unseen, data.new_per_day)
  const todayReview = data.today_review ?? data.due
  const allDone = data.total > 0 && todayReview === 0 && todayNew === 0

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>{COPY.nav.today}</h2>
        <span className="sub">{wordbookName}{data.total === 0 ? '（当前词本为空）' : ''}</span>
      </div>

      {noWork && (
        <div className="alert warn">
          当前词本还没有词条。去「词库」页导入或切换词本。
          <button className="btn sm" style={{ marginLeft: 10 }} onClick={() => onOpenWordbank()}>
            去词库
          </button>
        </div>
      )}

      <div className="card">
        <div className="grid-4" style={{ marginBottom: 18 }}>
          <div className="metric accent">
            <span className="n">{todayReview}</span>
            <span className="l">待复习{data.due > todayReview ? `（共 ${data.due} 到期）` : ''}</span>
          </div>
          <div className="metric">
            <span className="n">{todayNew}</span>
            <span className="l">今日新词</span>
          </div>
          <div className="metric">
            <span className="n">{data.today.reviews}</span>
            <span className="l">今日已答</span>
          </div>
          <div className="metric">
            <span className="n">{data.streak}</span>
            <span className="l">连续打卡</span>
          </div>
        </div>

        <div className="prog" style={{ marginBottom: 8 }}>
          <i style={{ width: `${data.progress}%` }} />
        </div>
        <div className="row" style={{ fontSize: 12, color: 'var(--muted)' }}>
          <span>已学 {data.learned} / {data.total}（{pct(data.progress)}）</span>
          <span style={{ textAlign: 'right' }}>
            剩余可学 {data.projection.remaining} 词
            {data.projection.remaining !== data.unseen ? '（不含已跳过的超基础词）' : ''}
            {data.projection.paused || data.projection.days_to_first_pass === null
              ? ' · 新词已暂停'
              : ` · 按 ${data.projection.new_per_day}/天 需 ${data.projection.days_to_first_pass} 天`}
          </span>
        </div>

        <button
          className="btn pri block"
          style={{ marginTop: 18, padding: 13, fontSize: 15 }}
          disabled={noWork || allDone}
          onClick={onStart}
        >
          {allDone ? (data.due > todayReview ? '今日配额已完成' : '今天已经清空了') : '开始今天的练习'}
        </button>

        {allDone && !noWork && (
          <div className="note" style={{ marginTop: 10, textAlign: 'center' }}>
            {data.pause_new && data.due === 0
              ? '今日新词已暂停，也没有到期的复习词。可调整计划后继续。'
              : data.due > todayReview
                ? (plan?.focus === 'mistakes'
                  ? `今日错题复习配额已完成（仍有 ${data.due} 个到期词，可调整学习重点或明天继续）。`
                  : `今日复习配额已完成（仍有 ${data.due} 个到期词，可调整复习上限或明天继续）。`)
                : '今天的新词与到期复习配额已完成。可以查看复盘，或明天再来。'}
          </div>
        )}
      </div>

      {plan && (
        <div className="card">
          <div className="card-title">今日计划</div>
          <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
            {plan.tasks.map((t) => (
              <span key={t.key} className="tag blue">
                {t.label} {t.count}{t.unit} · 约{t.estimate_min}分
              </span>
            ))}
          </div>
          <div className="note" style={{ marginTop: 10 }}>
            {plan.reason}
          </div>
          <div style={{ marginTop: 10 }}>
            <button className="btn sm" onClick={onOpenPlan}>查看 / 调整计划</button>
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-title">掌握度分布</div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 8 }}>
          {data.bands.map((b) => (
            <div key={b.key} className="metric">
              <span className="n" style={{ fontSize: 20 }}>{b.count}</span>
              <span className="l">{b.label}</span>
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-title">节奏</div>
        <div className="row" style={{ fontSize: 13 }}>
          <div>
            <div style={{ color: 'var(--muted)', fontSize: 12 }}>每天新词上限</div>
            <div style={{ fontWeight: 600, fontSize: 17 }}>{data.new_per_day}</div>
          </div>
          <div>
            <div style={{ color: 'var(--muted)', fontSize: 12 }}>每天复习上限</div>
            <div style={{ fontWeight: 600, fontSize: 17 }}>{data.review_per_day}</div>
          </div>
          <div>
            <div style={{ color: 'var(--muted)', fontSize: 12 }}>距考试</div>
            <div style={{ fontWeight: 600, fontSize: 17 }}>
              {data.projection.days_until_exam === null
                ? '未设置'
                : data.projection.days_until_exam > 0
                  ? `${data.projection.days_until_exam} 天`
                  : data.projection.days_until_exam === 0 ? '今天' : '已过考试日'}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
