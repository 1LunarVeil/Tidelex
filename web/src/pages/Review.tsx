import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Stats } from '../types'
import { downloadBlob, fmtDate, pct } from '../lib'

interface Props {
  wordbookId: string
  onOpenWord: (headword: string) => void
}

const EXAM_QTYPES = ['阅读理解', '完形填空', '新题型', '翻译', '写作', '词汇/语法', '其他']
const EXAM_CAUSES = ['词汇不认识', '长难句没读懂', '定位错误', '干扰项误导', '时间不够', '粗心', '逻辑不清']

export default function ReviewPage({ wordbookId }: Props) {
  const [stats, setStats] = useState<Stats | null>(null)
  const [report, setReport] = useState('')
  const [aiText, setAiText] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [msg, setMsg] = useState('')
  const [aiDegraded, setAiDegraded] = useState(false)
  // 真题/套卷记录（写入 exams 表，复盘统计真实读取）
  const [exQtype, setExQtype] = useState(EXAM_QTYPES[0])
  const [exPaper, setExPaper] = useState('')
  const [exDate, setExDate] = useState(new Date().toLocaleDateString('sv-SE'))
  const [exTotal, setExTotal] = useState(20)
  const [exCorrect, setExCorrect] = useState(0)
  const [exCauses, setExCauses] = useState<string[]>([])
  const [exNote, setExNote] = useState('')
  const [exBusy, setExBusy] = useState(false)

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

  useEffect(() => {
    const today = new Date().toLocaleDateString('sv-SE')
    if (exDate && exDate > today) setExDate(today)
  }, [exDate])

  const addExam = async () => {
    if (!Number.isFinite(exTotal) || !Number.isFinite(exCorrect)
      || exTotal <= 0 || exCorrect < 0 || exCorrect > exTotal || exTotal > 500) {
      setError('请填写有效的题数与正确数（总题数 1–500，正确数 0–总题数）')
      return
    }
    if (exDate && exDate > new Date().toLocaleDateString('sv-SE')) {
      setError('记录日期不能晚于今天')
      return
    }
    setExBusy(true)
    setError('')
    try {
      await api.addExam({
        qtype: exQtype,
        total: exTotal,
        correct: exCorrect,
        causes: exCauses,
        note: exNote.trim(),
        paper: exPaper.trim(),
        exam_date: exDate || undefined,
      })
      setMsg('已记录本次真题/套卷成绩，统计与建议已更新。')
      setExNote('')
      setExCauses([])
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '记录失败')
    } finally {
      setExBusy(false)
    }
  }

  const removeExam = async (id: number) => {
    if (!confirm('删除这条真题记录？')) return
    try {
      await api.deleteExam(id)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败')
    }
  }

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
    return (
      <div className="page">
        <div className="empty">
          {error ? <div className="alert err">{error}</div> : <><span className="spin" />统计中…</>}
          {error && <button className="btn" onClick={load}>重试</button>}
        </div>
      </div>
    )
  }

  const ov = stats.overview
  const diag = stats.diagnosis
  const maxReviews = Math.max(...stats.daily.map((d) => d.reviews), 1)
  const todayStr = new Date().toLocaleDateString('sv-SE')
  const tr = stats.translation

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>复盘</h2>
        <span className="sub">{ov.total} 词的进度 · 数据来自真实作答记录</span>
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
          <span className="l">词本进度</span>
        </div>
        <div className="card metric warn" style={{ padding: 14, margin: 0 }}>
          <span className="n">{ov.due}</span>
          <span className="l">今日到期</span>
        </div>
      </div>

      <div className="card">
        <div className="card-title">今日概况</div>
        <div className="row" style={{ fontSize: 13 }}>
          <span>今日作答 <strong>{ov.today.reviews}</strong> 次</span>
          <span>答错 <strong>{ov.today.wrong}</strong> 次</span>
          <span>单词作答时长约 <strong>{ov.today.minutes}</strong> 分钟</span>
          <span>
            翻译批改（30 天）<strong>{tr.total}</strong> 次
            {tr.ai_count > 0 && tr.avg_score_ai !== null ? ` · AI 均分 ${tr.avg_score_ai}` : ''}
            {tr.rule_count > 0 && tr.avg_score_rule !== null ? ` · 规则均分 ${tr.avg_score_rule}` : ''}
            {tr.total > 0 ? ` · AI ${tr.ai_count} / 规则 ${tr.rule_count}` : ''}
          </span>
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

      <div className="card">
        <div className="card-title">记录真题 / 套卷成绩</div>
        <div className="note" style={{ marginBottom: 10 }}>
          记录每次刷真题或套卷的题数、正确数和错因，复盘页会按题型统计正确率，并写入周报/诊断。
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <div className="field">
            <label>日期</label>
            <input type="date" value={exDate} onChange={(e) => setExDate(e.target.value)} />
          </div>
          <div className="field">
            <label>试卷 / 来源（可选）</label>
            <input
              type="text"
              value={exPaper}
              onChange={(e) => setExPaper(e.target.value)}
              placeholder="如 2024 英一 Text1"
            />
          </div>
          <div className="field">
            <label>题型</label>
            <select value={exQtype} onChange={(e) => setExQtype(e.target.value)}>
              {EXAM_QTYPES.map((q) => <option key={q} value={q}>{q}</option>)}
            </select>
          </div>
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <div className="field">
            <label>总题数</label>
            <input
              type="number"
              min={1}
              max={500}
              value={Number.isFinite(exTotal) ? exTotal : ''}
              onChange={(e) => setExTotal(e.target.value === '' ? NaN : Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label>正确数</label>
            <input
              type="number"
              min={0}
              max={500}
              value={Number.isFinite(exCorrect) ? exCorrect : ''}
              onChange={(e) => setExCorrect(e.target.value === '' ? NaN : Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label>备注（可选）</label>
            <input
              type="text"
              value={exNote}
              onChange={(e) => setExNote(e.target.value)}
              placeholder="用时、主要问题…"
            />
          </div>
        </div>
        <div className="field">
          <label>错因（可多选）</label>
          <div className="chips">
            {EXAM_CAUSES.map((c) => (
              <button
                key={c}
                className={`chip ${exCauses.includes(c) ? 'on' : ''}`}
                onClick={() => setExCauses((prev) =>
                  prev.includes(c) ? prev.filter((x) => x !== c) : [...prev, c],
                )}
              >
                {c}
              </button>
            ))}
          </div>
        </div>
        <div className="row" style={{ alignItems: 'center' }}>
          <button className="btn pri" disabled={exBusy} onClick={addExam}>
            {exBusy ? <><span className="spin" />保存中</> : '保存记录'}
          </button>
          <span className="note">正确率 {exTotal > 0 ? Math.round((exCorrect / exTotal) * 100) : 0}%</span>
        </div>
      </div>

      {stats.error_tags.length > 0 && (
        <div className="card">
          <div className="card-title">真题错因</div>
          <div className="note" style={{ marginBottom: 8 }}>
            按「套卷-错因」计数（套数 / 近 30 天套卷）；括号内为错题数加权的失分占比
            （每套卷的错题数归给第一个错因，各标签合计不超过 100%）。
          </div>
          {stats.error_tags.map((t) => (
            <div className="bar-row" key={t.tag}>
              <span className="name">{t.tag}</span>
              <span className="track">
                <i style={{ width: `${(t.count / stats.error_tags[0].count) * 100}%`, background: 'var(--bad)' }} />
              </span>
              <span className="val">
                {t.count} 套{t.wrong_questions !== undefined ? ` / 错 ${t.wrong_questions} 题` : ''}
                {t.wrong_share !== undefined ? `（${t.wrong_share}%）` : ''}
              </span>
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
          {stats.exams.recent.length > 0 && (
            <div style={{ marginTop: 12 }}>
              <div className="note" style={{ marginBottom: 6 }}>最近记录</div>
              <div className="list">
                {stats.exams.recent.map((e) => (
                  <div className="list-item" key={e.id}>
                    <span className="w" style={{ minWidth: 92 }}>{e.exam_date}</span>
                    <span className="m" style={{ whiteSpace: 'normal' }}>
                      {e.qtype}{e.paper ? ` · ${e.paper}` : ''} · {e.correct}/{e.total}（{e.accuracy}%）
                      {e.causes ? ` · ${e.causes}` : ''}
                      {e.note ? ` · ${e.note}` : ''}
                    </span>
                    <button className="btn sm ghost" onClick={() => removeExam(e.id)}>删除</button>
                  </div>
                ))}
              </div>
            </div>
          )}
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
