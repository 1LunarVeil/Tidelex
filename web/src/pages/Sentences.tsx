import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Sentence, SentenceStats, TranslationGrade } from '../types'
import PlayButton from '../components/PlayButton'

interface Props {
  voice: string
  onContext?: (sentence: string) => void
}

/** 句级批改在翻译批改基础上多了练习历史。 */
type SentenceGrade = TranslationGrade & {
  history?: { score: number; at: string }[]
  practice_count?: number
}

type Tab = 'practice' | 'library' | 'import'

const LEVEL_LABEL: Record<string, string> = {
  easy: '简单',
  mid: '中等',
  hard: '长难句',
}

const LEVEL_CLASS: Record<string, string> = {
  easy: 'tag grey',
  mid: 'tag blue',
  hard: 'tag red',
}

export default function SentencesPage({ voice, onContext }: Props) {
  const [tab, setTab] = useState<Tab>('practice')
  const [stats, setStats] = useState<SentenceStats | null>(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const refreshStats = useCallback(async () => {
    try {
      setStats(await api.sentenceStats())
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    refreshStats()
  }, [refreshStats])

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>长难句</h2>
        <span className="sub">
          {stats ? `${stats.total} 句 · 已练 ${stats.practiced}` : '加载中'}
        </span>
      </div>

      {msg && <div className="alert ok">{msg}</div>}
      {err && <div className="alert err">{err}</div>}

      <div className="card" style={{ padding: 10 }}>
        <div style={{ display: 'flex', gap: 6 }}>
          {([
            ['practice', '练习'],
            ['library', '句库'],
            ['import', '导入'],
          ] as [Tab, string][]).map(([key, label]) => (
            <button
              key={key}
              className={`chip ${tab === key ? 'on' : ''}`}
              style={{ flex: 1, borderRadius: 8, padding: '8px 12px' }}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'practice' && (
        <PracticeTab
          voice={voice}
          onContext={onContext}
          onDone={(m) => {
            setMsg(m)
            refreshStats()
          }}
          onErr={setErr}
        />
      )}

      {tab === 'library' && (
        <LibraryTab
          stats={stats}
          voice={voice}
          onChanged={refreshStats}
          setMsg={setMsg}
          setErr={setErr}
        />
      )}

      {tab === 'import' && (
        <ImportTab
          busy={busy}
          setBusy={setBusy}
          onDone={(m) => {
            setMsg(m)
            refreshStats()
            setTab('library')
          }}
          setErr={setErr}
        />
      )}
    </div>
  )
}

/* ---------------- 练习 ---------------- */

function PracticeTab({
  voice,
  onDone,
  onErr,
  onContext,
}: {
  voice: string
  onDone: (m: string) => void
  onErr: (m: string) => void
  onContext?: (sentence: string) => void
}) {
  const [queue, setQueue] = useState<Sentence[]>([])
  const [index, setIndex] = useState(0)
  const [answer, setAnswer] = useState('')
  const [result, setResult] = useState<SentenceGrade | null>(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [direction, setDirection] = useState<'en2zh' | 'zh2en'>('en2zh')
  const [elapsed, setElapsed] = useState(0)
  const startedAt = useRef(Date.now())
  const areaRef = useRef<HTMLTextAreaElement>(null)
  const reqSeq = useRef(0)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.pickSentences(5)
      reqSeq.current += 1
      setQueue(r.items)
      setIndex(0)
      setAnswer('')
      setResult(null)
      // 新一组默认英译中，避免方向状态跨组残留
      setDirection('en2zh')
      startedAt.current = Date.now()
    } catch (e) {
      onErr(e instanceof Error ? e.message : '取句失败')
    } finally {
      setLoading(false)
    }
  }, [onErr])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (!busy) {
      setElapsed(0)
      return
    }
    const t = setInterval(() => setElapsed((s) => s + 1), 1000)
    return () => clearInterval(t)
  }, [busy])

  const item = queue[index]
  const onContextRef = useRef(onContext)
  onContextRef.current = onContext

  useEffect(() => {
    onContextRef.current?.(item?.en || '')
  }, [item])

  const submit = async () => {
    if (!item?.id || !answer.trim() || busy) return
    setBusy(true)
    onErr('')
    const seq = ++reqSeq.current
    try {
      const r = await api.gradeSentence({
        sentence_id: item.id,
        direction,
        answer: answer.trim(),
      })
      if (seq !== reqSeq.current) return
      setResult(r)
    } catch (e) {
      if (seq !== reqSeq.current) return
      onErr(e instanceof Error ? e.message : '批改失败')
    } finally {
      setBusy(false)
    }
  }

  const next = () => {
    if (busy) return
    reqSeq.current += 1
    if (index + 1 >= queue.length) {
      onDone(`这组 ${queue.length} 句练完了。`)
      load()
      return
    }
    const nextItem = queue[index + 1]
    setIndex((i) => i + 1)
    setAnswer('')
    setResult(null)
    // 下一句没有译文时强制回到英译中，避免题干空白
    if (!nextItem?.zh) setDirection('en2zh')
    startedAt.current = Date.now()
    setTimeout(() => areaRef.current?.focus(), 30)
  }

  if (loading) {
    return <div className="card"><div className="empty"><span className="spin" />取句子…</div></div>
  }

  if (!item) {
    return (
      <div className="card">
        <div className="empty">
          <div className="big">句库里还没有句子</div>
          <div>去「导入」页粘贴一段真题原文，会自动切成长难句；也可以先加载内置示例句。</div>
          <div style={{ marginTop: 12 }}>
            <button
              className="btn pri"
              onClick={async () => {
                try {
                  const r = await api.importSampleSentences()
                  onDone(r.inserted > 0 ? `已加载 ${r.inserted} 句示例长难句。` : '示例句已在句库中。')
                  load()
                } catch (e) {
                  onErr(e instanceof Error ? e.message : '加载失败')
                }
              }}
            >
              加载示例长难句
            </button>
          </div>
        </div>
      </div>
    )
  }

  const canZh2en = Boolean(item.zh)

  return (
    <>
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>
            {index + 1} / {queue.length}
          </span>
          <div style={{ display: 'flex', gap: 5 }}>
            <span className={LEVEL_CLASS[item.level || 'mid']}>{LEVEL_LABEL[item.level || 'mid']}</span>
            {item.word_count ? <span className="tag grey">{item.word_count} 词</span> : null}
            {item.source ? <span className="tag grey">{item.source}</span> : null}
          </div>
        </div>

        <div style={{ display: 'flex', gap: 5, marginBottom: 14 }}>
          <button
            className={`chip ${direction === 'en2zh' ? 'on' : ''}`}
            style={{ flex: 1, borderRadius: 8 }}
            disabled={busy}
            onClick={() => {
              setDirection('en2zh')
              setResult(null)
            }}
          >
            英译中
          </button>
          <button
            className={`chip ${direction === 'zh2en' ? 'on' : ''}`}
            style={{ flex: 1, borderRadius: 8 }}
            disabled={!canZh2en || busy}
            onClick={() => {
              setDirection('zh2en')
              setResult(null)
            }}
            title={canZh2en ? '' : '这句还没有中文译文'}
          >
            中译英{canZh2en ? '' : '（缺译文）'}
          </button>
        </div>

        <div
          style={{
            fontSize: direction === 'en2zh' ? 19 : 17,
            lineHeight: 1.75,
            fontWeight: direction === 'en2zh' ? 500 : 400,
            marginBottom: 12,
            color: 'var(--ink)',
          }}
        >
          {direction === 'en2zh' ? item.en : item.zh}
        </div>

        {direction === 'en2zh' && (
          <div style={{ marginBottom: 12 }}>
            <PlayButton
              text={item.en}
              voice={voice}
              repeatOptions={[1, 2, 3]}
            />
          </div>
        )}

        {item.vocab_hits && item.vocab_hits.length > 0 && (
          <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 12 }}>
            句中含词本词：{item.vocab_hits.join('、')}
            {item.vocab_hit_count && item.vocab_hit_count > item.vocab_hits.length
              ? ` 等 ${item.vocab_hit_count} 个`
              : ''}
          </div>
        )}

        <textarea
          ref={areaRef}
          rows={4}
          value={answer}
          onChange={(e) => setAnswer(e.target.value)}
          placeholder={direction === 'en2zh' ? '写下你的中文翻译…' : '写下你的英文翻译…'}
          disabled={busy || Boolean(result)}
        />

        {!result && (
          <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
            <button
              className="btn pri"
              style={{ flex: 2 }}
              disabled={!answer.trim() || busy}
              onClick={submit}
            >
              {busy ? <><span className="spin" />批改中 {elapsed > 0 ? `· ${elapsed}s` : ''}</> : '提交批改'}
            </button>
            <button className="btn" style={{ flex: 1 }} disabled={busy} onClick={next}>跳过</button>
          </div>
        )}

        {busy && elapsed > 20 && (
          <div className="alert warn" style={{ marginTop: 10 }}>
            模型正在生成批改结果，请稍候。
          </div>
        )}
      </div>

      {result && (
        <>
          <ResultCard result={result} />
          <div className="card">
            <div style={{ display: 'flex', gap: 8 }}>
              <button className="btn pri" style={{ flex: 2 }} onClick={next}>
                下一句
              </button>
              <button
                className="btn"
                style={{ flex: 1 }}
                onClick={() => {
                  setResult(null)
                  setAnswer('')
                }}
              >
                重写
              </button>
            </div>
            {result.history && (result.practice_count ?? result.history.length) > 0 && (
              <div className="note" style={{ marginTop: 10 }}>
                这句练过 {result.practice_count ?? result.history.length} 次
                {result.history.length > 1 && (
                  <>，最近分数：{result.history.map((h) => Math.round(h.score)).join(' → ')}</>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </>
  )
}

function ResultCard({ result }: { result: TranslationGrade }) {  return (
    <div className="card">
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginBottom: 12 }}>
        <div
          style={{
            fontSize: 32,
            fontWeight: 680,
            color: result.score >= 80 ? 'var(--accent)' : result.score >= 50 ? 'var(--warn)' : 'var(--bad)',
          }}
        >
          {result.score}
        </div>
        <div>
          <div style={{ fontWeight: 550 }}>
            {result.score >= 80 ? '不错' : result.score >= 50 ? '及格线上' : '需要重写'}
          </div>
          <div className="note">{result.engine === 'ai' ? 'AI 四维批改' : '规则粗评'}</div>
        </div>
      </div>

      {Object.keys(result.dimensions || {}).length > 0 && (
        <div style={{ marginBottom: 12 }}>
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

      {result.errors.length > 0 && (
        <div className="list" style={{ marginTop: 10 }}>
          {result.errors.map((e, i) => (
            <div className="list-item" key={i} style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 3 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                {e.type && <span className="tag red">{e.type}</span>}
                <span style={{ fontWeight: 500 }}>{e.excerpt}</span>
              </div>
              <div style={{ fontSize: 13, color: 'var(--ink-3)' }}>{e.issue}</div>
              {e.suggestion && (
                <div style={{ fontSize: 13, color: 'var(--accent-dark)' }}>建议：{e.suggestion}</div>
              )}
            </div>
          ))}
        </div>
      )}

      {result.reference && (
        <div style={{ marginTop: 12, paddingTop: 12, borderTop: '1px dashed var(--line)' }}>
          <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 5 }}>参考译文</div>
          <div style={{ lineHeight: 1.8 }}>{result.reference}</div>
        </div>
      )}
    </div>
  )
}

/* ---------------- 句库 ---------------- */

function LibraryTab({
  stats,
  voice,
  onChanged,
  setMsg,
  setErr,
}: {
  stats: SentenceStats | null
  voice: string
  onChanged: () => void
  setMsg: (m: string) => void
  setErr: (m: string) => void
}) {
  const [items, setItems] = useState<Sentence[]>([])
  const [total, setTotal] = useState(0)
  const [source, setSource] = useState('')
  const [level, setLevel] = useState('')
  const [state, setState] = useState('all')
  const [order, setOrder] = useState('new')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [explain, setExplain] = useState<{ id: number; text: string; engine?: string } | null>(null)
  const [localHint, setLocalHint] = useState<{ id: number; text: string } | null>(null)
  const [editing, setEditing] = useState<number | null>(null)
  const [editZh, setEditZh] = useState('')
  const [editNotes, setEditNotes] = useState('')

  const startEdit = (s: Sentence) => {
    if (!s.id) return
    setEditing(s.id)
    setEditZh(s.zh || '')
    setEditNotes(s.notes || '')
  }

  const saveEdit = async (id: number) => {
    setBusy(true)
    setErr('')
    try {
      await api.patchSentence(id, { zh: editZh.trim(), notes: editNotes.trim() })
      setEditing(null)
      await load()
      onChanged()
      setMsg('译文/笔记已保存。')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const listSeq = useRef(0)
  const load = useCallback(async () => {
    const seq = ++listSeq.current
    setLoading(true)
    try {
      const r = await api.sentences({
        source, level, state, order, limit: 60, with_vocab: true,
      })
      if (seq !== listSeq.current) return
      setItems(r.items)
      setTotal(r.total)
    } catch (e) {
      if (seq !== listSeq.current) return
      setErr(e instanceof Error ? e.message : '加载失败')
    } finally {
      if (seq === listSeq.current) setLoading(false)
    }
  }, [source, level, state, order, setErr])

  useEffect(() => {
    load()
  }, [load])

  const doPrefill = async () => {
    if (!confirm('使用批量翻译模型逐句补充参考译文？')) return
    setBusy(true)
    setErr('')
    try {
      const r = await api.prefillTranslations(20)
      setMsg(r.message)
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '预生成失败')
    } finally {
      setBusy(false)
    }
  }

  const doExplain = async (s: Sentence) => {
    if (!s.id) return
    setBusy(true)
    setErr('')
    try {
      const r = await api.explainSentence(s.en, s.zh || undefined)
      setExplain({ id: s.id, text: r.text, engine: r.engine })
    } catch (e) {
      setErr(e instanceof Error ? e.message : '讲解失败')
    } finally {
      setBusy(false)
    }
  }

  const toggleFav = async (s: Sentence) => {
    if (!s.id) return
    try {
      await api.patchSentence(s.id, { favorite: !s.favorite })
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '操作失败')
    }
  }

  const toggleLocalHint = async (s: Sentence) => {
    if (!s.id) return
    if (localHint?.id === s.id) {
      setLocalHint(null)
      return
    }
    try {
      const full = await api.sentence(s.id)
      setLocalHint({ id: s.id, text: full.local_hint || '' })
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    }
  }

  const doDelete = async (s: Sentence) => {
    if (!s.id || !confirm('删除这句？')) return
    try {
      await api.deleteSentence(s.id)
      await load()
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '删除失败')
    }
  }

  return (
    <>
      {stats && (
        <div className="grid-4" style={{ marginBottom: 12, gap: 8 }}>
          <div className="card metric" style={{ padding: 12, margin: 0 }}>
            <span className="n" style={{ fontSize: 20 }}>{stats.total}</span>
            <span className="l">总句数</span>
          </div>
          <div className="card metric" style={{ padding: 12, margin: 0 }}>
            <span className="n" style={{ fontSize: 20 }}>{stats.by_level.hard || 0}</span>
            <span className="l">长难句</span>
          </div>
          <div className="card metric" style={{ padding: 12, margin: 0 }}>
            <span className="n" style={{ fontSize: 20 }}>{stats.practiced}</span>
            <span className="l">练过</span>
          </div>
          <div className="card metric warn" style={{ padding: 12, margin: 0 }}>
            <span className="n" style={{ fontSize: 20 }}>{stats.untranslated}</span>
            <span className="l">缺译文</span>
          </div>
        </div>
      )}

      <div className="card">
        <div className="row" style={{ marginBottom: 10 }}>
          <select value={source} onChange={(e) => setSource(e.target.value)} style={{ flex: 1 }}>
            <option value="">全部来源</option>
            {stats?.sources.map((s) => (
              <option key={s.source} value={s.source}>
                {s.source}（{s.count}）
              </option>
            ))}
          </select>
          <select value={level} onChange={(e) => setLevel(e.target.value)} style={{ flex: 1 }}>
            <option value="">全部难度</option>
            <option value="hard">长难句</option>
            <option value="mid">中等</option>
            <option value="easy">简单</option>
          </select>
          <select value={state} onChange={(e) => setState(e.target.value)} style={{ flex: 1 }}>
            <option value="all">全部</option>
            <option value="favorite">收藏</option>
            <option value="unpracticed">未练过</option>
            <option value="untranslated">缺译文</option>
          </select>
          <select value={order} onChange={(e) => setOrder(e.target.value)} style={{ flex: 1 }}>
            <option value="new">最新</option>
            <option value="weak">最弱优先</option>
          </select>
        </div>

        {stats && stats.untranslated > 0 && (
          <button className="btn sm" disabled={busy} onClick={doPrefill} style={{ marginBottom: 10 }}>
            {busy ? <><span className="spin" />处理中</> : `批量补译文（最多 20 句）`}
          </button>
        )}

        <div className="note" style={{ marginBottom: 10 }}>共 {total} 句，显示前 60 条</div>

        {loading && <div className="empty"><span className="spin" />加载…</div>}

        <div className="list">
          {items.map((s) => (
            <div key={s.id} style={{ borderBottom: '1px solid var(--line-soft)', padding: '11px 13px' }}>
              <div style={{ display: 'flex', gap: 6, marginBottom: 5, flexWrap: 'wrap', alignItems: 'center' }}>
                <span className={LEVEL_CLASS[s.level || 'mid']}>{LEVEL_LABEL[s.level || 'mid']}</span>
                <span className="tag grey">{s.word_count} 词</span>
                {s.source && <span className="tag grey">{s.source}</span>}
                {s.practice_count ? (
                  <span className={`tag ${(s.best_score ?? 0) >= 80 ? '' : 'red'}`}>
                    练 {s.practice_count} 次 · 最好 {Math.round(s.best_score ?? 0)}
                  </span>
                ) : (
                  <span className="tag grey">未练</span>
                )}
                {!s.zh && <span className="tag red">缺译文</span>}
              </div>

              <div style={{ fontSize: 14.5, lineHeight: 1.7, marginBottom: 5 }}>{s.en}</div>
              {editing === s.id ? (
                <div style={{ marginTop: 8 }}>
                  <div className="field">
                    <label>参考译文</label>
                    <textarea
                      rows={2}
                      value={editZh}
                      onChange={(e) => setEditZh(e.target.value)}
                      placeholder="填写中文译文后，这句就能做中译英练习"
                    />
                  </div>
                  <div className="field">
                    <label>结构笔记（可选）</label>
                    <textarea
                      rows={2}
                      value={editNotes}
                      onChange={(e) => setEditNotes(e.target.value)}
                      placeholder="主谓宾、从句类型、翻译要点…"
                    />
                  </div>
                  <div className="row">
                    <button className="btn sm pri" disabled={busy} onClick={() => s.id && saveEdit(s.id)}>
                      保存
                    </button>
                    <button className="btn sm" disabled={busy} onClick={() => setEditing(null)}>
                      取消
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  {s.zh && (
                    <div style={{ fontSize: 13, color: 'var(--ink-3)', lineHeight: 1.7 }}>
                      {s.zh}
                      {s.zh_engine?.startsWith('ai:') && (
                        <span style={{ fontSize: 10.5, color: 'var(--muted)', marginLeft: 6 }}>
                          （AI 译）
                        </span>
                      )}
                    </div>
                  )}
                  {s.notes && (
                    <div className="note" style={{ marginTop: 4, whiteSpace: 'pre-wrap' }}>笔记：{s.notes}</div>
                  )}
                </>
              )}

              <div style={{ display: 'flex', gap: 5, marginTop: 7, alignItems: 'center', flexWrap: 'wrap' }}>
                <PlayButton text={s.en} voice={voice} compact />
                <button className="btn sm" onClick={() => toggleFav(s)}>
                  {s.favorite ? '★ 已收藏' : '☆ 收藏'}
                </button>
                <button className="btn sm" disabled={busy} onClick={() => doExplain(s)}>讲结构</button>
                <button className="btn sm" onClick={() => toggleLocalHint(s)}>结构提示</button>
                <button className="btn sm" onClick={() => startEdit(s)}>
                  {s.zh ? '改译文/笔记' : '补译文'}
                </button>
                <button className="btn sm ghost" onClick={() => doDelete(s)}>删除</button>
              </div>

              {explain !== null && explain.id === s.id && (
                <div className="alert ok" style={{ marginTop: 8, whiteSpace: 'pre-wrap', lineHeight: 1.8 }}>
                  {explain.text}
                  {explain.engine === 'rule' && <div className="note">（本地结构提示）</div>}
                </div>
              )}
              {localHint !== null && localHint.id === s.id && (
                <div className="alert warn" style={{ marginTop: 8, whiteSpace: 'pre-wrap', lineHeight: 1.8 }}>
                  {localHint.text}
                </div>
              )}
            </div>
          ))}
          {!loading && items.length === 0 && (
            <div className="list-item"><span className="note">没有符合条件的句子</span></div>
          )}
        </div>
      </div>
    </>
  )
}

/* ---------------- 导入 ---------------- */

function ImportTab({
  busy,
  setBusy,
  onDone,
  setErr,
}: {
  busy: boolean
  setBusy: (b: boolean) => void
  onDone: (m: string) => void
  setErr: (m: string) => void
}) {
  const [text, setText] = useState('')
  const [source, setSource] = useState('')
  const [minWords, setMinWords] = useState(18)

  const doImport = async () => {
    setBusy(true)
    setErr('')
    try {
      const r = await api.importSentences({
        text,
        source: source.trim() || 'imported',
        min_words: minWords,
        auto_split: true,
      })
      onDone(
        `收进 ${r.inserted} 句（检查了 ${r.checked} 句，跳过 ${r.skipped} 句）`,
      )
      setText('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card">
      <div className="card-title">粘贴真题原文</div>
      <div className="note" style={{ marginBottom: 10 }}>
        句库来源：① 粘贴真题阅读/翻译原文，自动切句并按「最少词数」过滤短句；
        ② 翻译页点「存入句库」保存单句；③ 首次使用可加载内置示例句（自编，非真题原文）。
      </div>

      <div className="row" style={{ marginBottom: 10 }}>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>来源标记</label>
          <input
            type="text"
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder="如 2019英一 Text3 · 自拟"
          />
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <label>最少词数（低于此值跳过）</label>
          <input
            type="number"
            min={0}
            max={80}
            value={minWords}
            onChange={(e) => setMinWords(Number(e.target.value))}
          />
        </div>
      </div>

      <textarea
        rows={10}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="粘贴英文原文，可以多段…"
        style={{ lineHeight: 1.8 }}
      />

      <div className="row" style={{ marginTop: 10 }}>
        <button
          className="btn pri"
          style={{ flex: 2 }}
          disabled={busy || text.trim().length < 20}
          onClick={doImport}
        >
          {busy ? <><span className="spin" />导入中</> : '切句并导入'}
        </button>
        <button
          className="btn"
          style={{ flex: 1 }}
          disabled={busy}
          onClick={async () => {
            setBusy(true)
            setErr('')
            try {
              const r = await api.importSampleSentences()
              onDone(r.inserted > 0 ? `已加载 ${r.inserted} 句示例长难句。` : '示例句已在句库中。')
            } catch (e) {
              setErr(e instanceof Error ? e.message : '加载失败')
            } finally {
              setBusy(false)
            }
          }}
        >
          加载示例句
        </button>
      </div>

      <div className="note" style={{ marginTop: 10 }}>
        导入后可在「句库」页补充译文；有译文即可练习中译英。
      </div>
    </div>
  )
}
