import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Stats } from '../types'
import { downloadBlob, fmtDate, pct } from '../lib'

interface Props {
  wordbookId: string
  onOpenWord: (headword: string) => void
}

export default function ReviewPage({ wordbookId }: Props) {
  const [stats, setStats] = useState<Stats | null>(null)
  const [report, setReport] = useState('')
  const [aiText, setAiText] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [msg, setMsg] = useState('')
  const [aiDegraded, setAiDegraded] = useState(false)

  const load = useCallback(async () => {
    try {
      const s = await api.stats(wordbookId, 14)
      setStats(s)
      setError('')
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    }
  }, [wordbookId])

  useEffect(() => {
    load()
  }, [load])

  const genReport = async (withAi: boolean) => {
    setBusy(true)
    setError('')
    setAiDegraded(false)
    try {
      const r = await api.report(withAi, wordbookId)
      setReport(withAi && r.ai ? r.ai : r.diagnosis_markdown)
      setAiText(withAi ? r.ai : null)
      if (withAi && !r.ai) setAiDegraded(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : '生成失败')
    } finally {
      setBusy(false)
    }
  }

  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setMsg('已复制到剪贴板')
    } catch {
      setMsg('复制失败，请手动选中复制')
    }
  }

  const exportMarkdown = async () => {
    try {
      const r = await api.exportReport(wordbookId)
      downloadBlob(r.markdown, r.filename, 'text/markdown')
      setMsg(`已导出 ${r.filename}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '导出失败')
    }
  }

  if (!stats) {
    return <div className="page"><div className="empty"><span className="spin" />统计中…</div></div>
  }

  const ov = stats.overview
  const diag = stats.diagnosis
  const maxReviews = Math.max(...stats.daily.map((d) => d.reviews), 1)
  const todayStr = new Date().toLocaleDateString('sv-SE')

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>复盘</h2>
        <span className="sub">{ov.total} 词的进度</span>
      </div>

      {error && <div className="alert err">{error}</div>}
      {msg && <div className="alert ok">{msg}</div>}

      <div className="grid-4" style={{ marginBottom: 14 }}>
        <div className="card metric" style={{ padding: 14, margin: 0 }}>
          <span className="n">{ov.streak}</span>
          <span className="l">连续打卡</span>
        </div>
        <div className="card metric accent" style={{ padding: 14, margin: 0 }}>
          <span className="n">{ov.learned}</span>
          <span className="l">已学词数</span>
        </div>
        <div className="card metric" style={{ padding: 14, margin: 0 }}>
          <span className="n">{pct(ov.progress)}</span>
          <span className="l">大纲进度</span>
        </div>
        <div className="card metric warn" style={{ padding: 14, margin: 0 }}>
          <span className="n">{ov.due}</span>
          <span className="l">今日到期</span>
        </div>
      </div>

      <div className="card">
        <div className="card-title">学习诊断（规则引擎）</div>
        <div className="row" style={{ alignItems: 'baseline', marginBottom: 8 }}>
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>当前瓶颈</span>
          <strong>{diag.bottleneck}</strong>
          <span style={{ fontSize: 12, color: 'var(--muted)', textAlign: 'right' }}>
            近 7 天 {diag.total_reviews} 次
            {diag.avg_accuracy !== null && ` · 正确率 ${diag.avg_accuracy}%`}
          </span>
        </div>
        <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.9, fontSize: 13.5 }}>
          {diag.advice.map((a, i) => <li key={i}>{a}</li>)}
        </ul>
      </div>

      <div className="card">
        <div className="card-title">近 14 天作答量</div>
        <div className="heatmap">
          {stats.daily.map((d) => {
            const level =
              d.reviews === 0 ? '' : d.reviews < 20 ? 'l1' : d.reviews < 50 ? 'l2' : d.reviews < 100 ? 'l3' : 'l4'
            const isToday = d.date === todayStr
            return (
              <div
                key={d.date}
                className={`heat-cell ${level} ${isToday ? 'today' : ''}`}
                title={`${d.date}：${d.reviews} 次作答，正确率 ${d.accuracy ?? '—'}%`}
              >
                {d.reviews > 0 ? d.reviews : ''}
              </div>
            )
          })}
        </div>
        <div className="row" style={{ marginTop: 12, fontSize: 12, color: 'var(--muted)' }}>
          <span>最深 {maxReviews} 次/天</span>
          <span style={{ textAlign: 'right' }}>颜色越深 = 那天练得越多</span>
        </div>
      </div>

      <div className="card">
        <div className="card-title">分题型表现（近 30 天）</div>
        {stats.modes.length === 0 && <div className="note">还没有作答记录。</div>}
        {stats.modes.map((m) => (
          <div key={m.mode} style={{ marginBottom: 12 }}>
            <div className="bar-row">
              <span className="name">{m.label}</span>
              <span className="track"><i style={{ width: `${m.accuracy}%` }} /></span>
              <span className="val">{m.accuracy}%</span>
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--muted)', paddingLeft: 94 }}>
              {m.count} 次 · 平均 {m.avg_seconds}s
            </div>
          </div>
        ))}
      </div>

      <div className="card">
        <div className="card-title">反复出错的词</div>
        {stats.hardest.length === 0 && <div className="note">还没有错词记录。</div>}
        <div className="list">
          {stats.hardest.map((w) => (
            <div className="list-item" key={w.id}>
              <span className="w">{w.headword}</span>
              <span className="m">{w.trans.join('；')}</span>
              <span className="tag red">错 {w.lapses}</span>
              <span className="tag grey">{w.attempts} 次</span>
            </div>
          ))}
        </div>
      </div>

      {stats.error_tags.length > 0 && (
        <div className="card">
          <div className="card-title">真题错因</div>
          {stats.error_tags.map((t) => (
            <div className="bar-row" key={t.tag}>
              <span className="name">{t.tag}</span>
              <span className="track">
                <i style={{ width: `${(t.count / stats.error_tags[0].count) * 100}%`, background: 'var(--bad)' }} />
              </span>
              <span className="val">{t.count}</span>
            </div>
          ))}
        </div>
      )}

      {stats.exams.by_type.length > 0 && (
        <div className="card">
          <div className="card-title">真题分题型正确率</div>
          <div className="list">
            {stats.exams.by_type.map((e) => (
              <div className="list-item" key={e.qtype}>
                <span className="w">{e.qtype}</span>
                <span className="m">{e.correct} / {e.total}（{e.sessions} 组）</span>
                <span className={`tag ${e.accuracy < 60 ? 'red' : ''}`}>{e.accuracy}%</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-title">周报与学习报告</div>
        <div className="row" style={{ marginBottom: 12, flexWrap: 'wrap' }}>
          <button className="btn pri" disabled={busy} onClick={() => genReport(true)}>
            {busy ? <><span className="spin" />生成中</> : 'AI 生成周报'}
          </button>
          <button className="btn" disabled={busy} onClick={() => genReport(false)}>
            规则版诊断报告
          </button>
          <button className="btn" disabled={!report} onClick={() => copy(report)}>复制</button>
          <button className="btn" onClick={exportMarkdown}>导出 Markdown</button>
        </div>

        {aiDegraded && (
          <div className="alert warn" style={{ marginBottom: 10 }}>
            AI 端点暂不可用，已生成规则版诊断报告。
          </div>
        )}

        {aiText && (
          <div style={{ marginBottom: 14 }}>
            <div className="alert ok" style={{ whiteSpace: 'pre-wrap', lineHeight: 1.8 }}>
              {aiText}
            </div>
          </div>
        )}

        {report && <pre className="report">{report}</pre>}
        {!report && (
          <div className="note">
            AI 版结合学习数据给出瓶颈判断与下一步建议；AI 不可用时使用规则版诊断；
            也可以导出 Markdown 保存或分享。
          </div>
        )}
        <div className="note" style={{ marginTop: 8 }}>最近更新：{fmtDate(new Date().toISOString())}</div>
      </div>
    </div>
  )
}
