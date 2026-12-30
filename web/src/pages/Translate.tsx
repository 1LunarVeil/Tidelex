import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { TranslationGrade } from '../types'
import PlayButton from '../components/PlayButton'

interface Props {
  voice: string
  onContext?: (sentence: string) => void
}

const SAMPLES = [
  {
    label: '英一 · 长难句',
    source:
      'The very fact that this attitude is so widespread suggests that it is not merely a matter of individual preference but a reflection of deeper structural forces.',
    reference:
      '这种态度如此普遍，恰恰说明它并非个人偏好问题，而是更深层结构性力量的反映。',
  },
  {
    label: '英二 · 图表描述',
    source:
      'As is shown in the chart, the number of people who chose to travel abroad rose sharply from 2000 to 2010, before levelling off.',
    reference:
      '如图所示，选择出国旅游的人数从 2000 年到 2010 年急剧上升，随后趋于平稳。',
  },
  {
    label: '中译英',
    source: '越来越多的年轻人开始意识到，持续学习比一时的学历更重要。',
    reference:
      'More and more young people are beginning to realize that continuous learning matters more than a one-off academic degree.',
  },
]

export default function TranslatePage({ voice, onContext }: Props) {
  const [mode, setMode] = useState<'en2zh' | 'zh2en'>('en2zh')
  const [source, setSource] = useState(SAMPLES[0].source)
  const [reference, setReference] = useState(SAMPLES[0].reference)
  const [answer, setAnswer] = useState('')
  const [result, setResult] = useState<TranslationGrade | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [msg, setMsg] = useState('')
  const [explain, setExplain] = useState('')
  const [explainEngine, setExplainEngine] = useState('')
  const [explainBusy, setExplainBusy] = useState(false)
  const [elapsed, setElapsed] = useState(0)
  const gradeSeq = useRef(0)
  const explainSeq = useRef(0)
  const onContextRef = useRef(onContext)
  onContextRef.current = onContext

  useEffect(() => {
    onContextRef.current?.(source.slice(0, 300))
  }, [source])

  useEffect(() => {
    if (!busy) {
      setElapsed(0)
      return
    }
    const t = setInterval(() => setElapsed((s) => s + 1), 1000)
    return () => clearInterval(t)
  }, [busy])

  const invalidateInFlight = () => {
    gradeSeq.current += 1
    explainSeq.current += 1
  }

  const grade = async () => {
    if (!source.trim() || !answer.trim() || busy) return
    setBusy(true)
    setError('')
    setMsg('')
    setExplain('')
    const seq = ++gradeSeq.current
    try {
      const r = await api.gradeTranslation({
        source: source.trim(),
        answer: answer.trim(),
        direction: mode,
        reference: reference.trim() || undefined,
      })
      if (seq !== gradeSeq.current) return
      setResult(r)
    } catch (e) {
      if (seq !== gradeSeq.current) return
      setError(e instanceof Error ? e.message : '批改失败')
    } finally {
      setBusy(false)
    }
  }

  const doExplain = async () => {
    if (!source.trim() || explainBusy) return
    setExplainBusy(true)
    setExplain('')
    setExplainEngine('')
    setError('')
    const seq = ++explainSeq.current
    try {
      const r = await api.explainSentence(source.trim(), reference.trim())
      if (seq !== explainSeq.current) return
      setExplain(r.text)
      setExplainEngine(r.engine)
    } catch (e) {
      if (seq !== explainSeq.current) return
      setError(e instanceof Error ? e.message : '讲解失败')
    } finally {
      setExplainBusy(false)
    }
  }

  const useSample = (i: number) => {
    if (busy || explainBusy) return
    invalidateInFlight()
    const s = SAMPLES[i]
    setSource(s.source)
    setReference(s.reference)
    setMode(s.label === '中译英' ? 'zh2en' : 'en2zh')
    setAnswer('')
    setResult(null)
    setExplain('')
    setExplainEngine('')
    setError('')
    setMsg('')
  }

  const addToSentenceLib = async () => {
    if (!source.trim()) return
    if (mode === 'zh2en') {
      setError('长难句句库存放英文原句：请切到「英译中」或直接粘贴英文原句再保存。')
      return
    }
    try {
      const r = await api.importSentences({
        items: [{ en: source.trim(), zh: reference.trim() || undefined }],
        source: 'translate',
      })
      setMsg(r.inserted ? '已加入长难句句库，可在练习中重练。' : '这句已在句库中。')
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存失败')
    }
  }

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>翻译</h2>
        <span className="sub">中英互译 · 4 维批改</span>
      </div>

      {error && <div className="alert err">{error}</div>}
      {msg && <div className="alert ok">{msg}</div>}

      <div className="card">
        <div className="card-title">选一句开始</div>
        <div className="chips">
          {SAMPLES.map((s, i) => (
            <button key={i} className="chip" disabled={busy || explainBusy} onClick={() => useSample(i)}>
              {s.label}
            </button>
          ))}
          <button
            className="chip"
            disabled={busy || explainBusy}
            onClick={() => {
              if (busy || explainBusy) return
              invalidateInFlight()
              setSource('')
              setReference('')
              setAnswer('')
              setResult(null)
              setExplain('')
              setExplainEngine('')
            }}
          >
            自己输入
          </button>
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ marginBottom: 12 }}>
          <button
            className={`chip ${mode === 'en2zh' ? 'on' : ''}`}
            style={{ flex: 1, borderRadius: 8 }}
            disabled={busy || explainBusy}
            onClick={() => {
              if (busy || explainBusy) return
              invalidateInFlight()
              setMode('en2zh')
              setResult(null)
            }}
          >
            英译中
          </button>
          <button
            className={`chip ${mode === 'zh2en' ? 'on' : ''}`}
            style={{ flex: 1, borderRadius: 8 }}
            disabled={busy || explainBusy}
            onClick={() => {
              if (busy || explainBusy) return
              invalidateInFlight()
              setMode('zh2en')
              setResult(null)
            }}
          >
            中译英
          </button>
        </div>

        <div className="field">
          <label>{mode === 'en2zh' ? '英文原文' : '中文原文'}</label>
          <textarea
            rows={3}
            value={source}
            onChange={(e) => {
              setSource(e.target.value)
              setResult(null)
              setExplain('')
            }}
            disabled={busy || explainBusy}
            placeholder="粘贴一句长难句…"
          />
        </div>

        {mode === 'en2zh' && source.trim() && (
          <div style={{ marginBottom: 12 }}>
            <PlayButton text={source} voice={voice} repeatOptions={[1, 2]} />
          </div>
        )}

        <div className="field">
          <label>我的译文</label>
          <textarea
            rows={4}
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            disabled={busy || explainBusy}
            placeholder={mode === 'en2zh' ? '写你的中文翻译…' : '写你的英文翻译…'}
          />
        </div>

        <div className="field">
          <label>参考译文（可选）</label>
          <textarea
            rows={2}
            value={reference}
            onChange={(e) => setReference(e.target.value)}
            disabled={busy || explainBusy}
            placeholder="填写标准译文可提高批改参考价值"
          />
        </div>

        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button
            className="btn pri"
            style={{ flex: 2 }}
            disabled={busy || explainBusy || !source.trim() || !answer.trim()}
            onClick={grade}
          >
            {busy ? (
              <>
                <span className="spin" />
                批改中 {elapsed > 0 ? `· 已等 ${elapsed}s` : ''}
              </>
            ) : (
              '批改'
            )}
          </button>
          <button className="btn" disabled={busy || explainBusy || !source.trim()} onClick={doExplain}>
            {explainBusy ? <><span className="spin" />分析中</> : '讲结构'}
          </button>
          <button className="btn" disabled={busy || explainBusy || !source.trim()} onClick={addToSentenceLib}>
            存入句库
          </button>
        </div>
      </div>

      {explain && (
        <div className="card">
          <div className="card-title">
            句子结构 {explainEngine === 'rule' ? '（本地提示）' : ''}
          </div>
          <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.85, fontSize: 14 }}>{explain}</div>
        </div>
      )}

      {result && (
        <>
          <div className="card">
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginBottom: 14 }}>
              <div style={{ fontSize: 34, fontWeight: 680, color: result.score >= 80 ? 'var(--accent)' : result.score >= 50 ? 'var(--warn)' : 'var(--bad)' }}>
                {result.score}
              </div>
              <div>
                <div style={{ fontWeight: 550 }}>
                  {result.score >= 80 ? '不错' : result.score >= 50 ? '及格线上' : '需要重写'}
                </div>
                <div className="note">
                  引擎：{result.engine === 'ai' ? `AI 四维批改${result.model ? `（${result.model}）` : ''}` : '规则参考分（仅作参考）'}
                  {result.cached && ' · 缓存结果'}
                </div>
              </div>
            </div>

            {Object.keys(result.dimensions).length > 0 && (
              <div style={{ marginBottom: 14 }}>
                {[
                  ['faithfulness', '忠实'],
                  ['fluency', '通顺'],
                  ['grammar', '语法'],
                  ['terminology', '用词'],
                ].map(([key, label]) =>
                  result.dimensions[key] !== undefined ? (
                    <div className="bar-row" key={key}>
                      <span className="name">{label}</span>
                      <span className="track"><i style={{ width: `${result.dimensions[key]}%` }} /></span>
                      <span className="val">{result.dimensions[key]}</span>
                    </div>
                  ) : null,
                )}
              </div>
            )}

            {result.summary && <div className="alert ok">{result.summary}</div>}

            {result.missed_terms && result.missed_terms.length > 0 && (
              <div className="alert warn">
                疑似漏译的关键术语：{result.missed_terms.join('、')}
              </div>
            )}
          </div>

          {result.errors.length > 0 && (
            <div className="card">
              <div className="card-title">逐处问题</div>
              <div className="list">
                {result.errors.map((e, i) => (
                  <div className="list-item" key={i} style={{ alignItems: 'flex-start', flexDirection: 'column', gap: 3 }}>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', width: '100%' }}>
                      {e.type && <span className="tag red">{e.type}</span>}
                      <span style={{ fontWeight: 500 }}>{e.excerpt}</span>
                    </div>
                    <div style={{ fontSize: 13, color: 'var(--ink-3)' }}>{e.issue}</div>
                    {e.suggestion && (
                      <div style={{ fontSize: 13, color: 'var(--accent-dark)' }}>
                        建议：{e.suggestion}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {result.reference && (
            <div className="card">
              <div className="card-title">参考译文</div>
              <div style={{ lineHeight: 1.8 }}>{result.reference}</div>
            </div>
          )}
        </>
      )}
    </div>
  )
}
