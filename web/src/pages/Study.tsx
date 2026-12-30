import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import type { AnswerResult, Mode, Queue, QueueItem, QueueMode } from '../types'
import { fmtInterval, playText, posLabel, stripPos } from '../lib'
import PlayButton from '../components/PlayButton'

interface Props {
  wordbookId: string
  voice: string
  autoAudio: boolean
  queueMode: QueueMode
  limit?: number
  focus?: string
  onFinished: () => void
  onExit: () => void
  /** 把当前题目的单词告诉上层 AI 助教上下文 */
  onContext?: (word: string) => void
}

const MODE_LABEL: Record<Mode, string> = {
  recognize: '认词',
  spell: '拼写',
  recall: '释义回忆',
  dictation: '听写',
}

const MODE_HINT: Record<Mode, string> = {
  recognize: '看一眼，判断认不认识',
  spell: '看中文和词性，写出英文单词',
  recall: '看英文，写出中文释义',
  dictation: '听发音，写出英文单词',
}

const FEEDBACK_TAGS = [
  { key: 'hard', label: '太难' },
  { key: 'easy', label: '太简单' },
  { key: 'forget', label: '记不住' },
  { key: 'example', label: '看不懂例句' },
]

export default function StudyPage({
  wordbookId,
  voice,
  autoAudio,
  queueMode,
  limit,
  focus,
  onFinished,
  onExit,
  onContext,
}: Props) {
  const [queue, setQueue] = useState<Queue | null>(null)
  const [index, setIndex] = useState(0)
  const [input, setInput] = useState('')
  const [result, setResult] = useState<AnswerResult | null>(null)
  const [revealed, setRevealed] = useState(false)
  const [hint, setHint] = useState('')
  const [hintsUsed, setHintsUsed] = useState(0)
  const [hintBusy, setHintBusy] = useState(false)
  const [feedbackSent, setFeedbackSent] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const startedAt = useRef<number>(Date.now())
  const inputRef = useRef<HTMLInputElement>(null)
  const pageRef = useRef<HTMLDivElement>(null)
  const onContextRef = useRef(onContext)
  const autoAudioRef = useRef(autoAudio)
  const hintSeq = useRef(0)
  const answerSeq = useRef(0)
  const clientToken = useRef('')
  onContextRef.current = onContext
  autoAudioRef.current = autoAudio

  useEffect(() => {
    let alive = true
    api
      .queue(wordbookId, queueMode, limit || 0, focus || '')
      .then((q) => {
        if (!alive) return
        setQueue(q)
        setIndex(0)
        startedAt.current = Date.now()
      })
      .catch((e) => alive && setError(e.message))
    return () => {
      alive = false
    }
  }, [wordbookId, queueMode, limit, focus])

  const item: QueueItem | null = queue?.items[index] ?? null
  const total = queue?.items.length ?? 0
  const done = index

  const say = useCallback(
    (text: string, rate?: number) =>
      playText(text, { voice, rate, repeat: 1 }).catch(() => {}),
    [voice],
  )
  const sayRef = useRef(say)
  sayRef.current = say

  // 只在题目真正切换时重置状态。onContext / say 等回调不能放进依赖，
  // 否则父组件每次渲染都会生成新函数，导致输入和“看答案”被反复清空（闪屏根因）。
  useEffect(() => {
    if (!item) {
      onContextRef.current?.('')
      return
    }
    onContextRef.current?.(item.headword)
    if (autoAudioRef.current) {
      if (item.mode === 'recognize' || item.mode === 'recall' || item.mode === 'dictation') {
        sayRef.current(item.headword)
      }
    }
    startedAt.current = Date.now()
    hintSeq.current += 1
    answerSeq.current += 1
    clientToken.current = ''
    setInput('')
    setResult(null)
    setRevealed(false)
    setHint('')
    setHintsUsed(0)
    setFeedbackSent('')
    setError('')
    if (item.mode !== 'recognize') {
      const timer = window.setTimeout(() => inputRef.current?.focus(), 30)
      return () => window.clearTimeout(timer)
    }
  }, [item])

  useEffect(() => {
    if (revealed && item && !result) {
      // 看答案后把焦点放回页面容器，Enter 仍可继续，不会触发按钮双重事件
      window.setTimeout(() => pageRef.current?.focus(), 20)
    }
  }, [revealed, item, result])

  const submit = async (selfRating?: number) => {
    if (!item || busy) return
    if (item.mode !== 'recognize' && !input.trim() && selfRating === undefined) return

    setBusy(true)
    setError('')
    const seq = answerSeq.current
    if (!clientToken.current) {
      clientToken.current = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    }
    try {
      const res = await api.answer({
        wordbook_id: wordbookId,
        word_id: item.word_id,
        mode: item.mode,
        answer: input.trim(),
        elapsed_ms: Math.min(600_000, Math.max(0, Date.now() - startedAt.current)),
        self_rating: selfRating,
        client_token: clientToken.current,
      })
      if (seq !== answerSeq.current) return
      setResult(res)
      setRevealed(true)
      if (!res.correct && (item.mode === 'spell' || item.mode === 'dictation')) {
        say(item.headword)
      }
    } catch (e) {
      if (seq !== answerSeq.current) return
      setError(e instanceof Error ? e.message : '提交失败')
    } finally {
      setBusy(false)
    }
  }

  const askHint = async () => {
    if (!item || hintBusy) return
    setHintBusy(true)
    const seq = hintSeq.current
    try {
      const r = await api.hint({
        word: item.headword,
        trans: item.trans,
        pos: item.pos,
        mode: item.mode,
        attempt: input,
        hints_used: hintsUsed,
      })
      // 题目已切换则丢弃迟到的提示
      if (seq !== hintSeq.current) return
      setHint(`${r.hint}${r.reveal_first ? `（${r.reveal_first}…）` : ''}`)
      setHintsUsed((n) => n + 1)
    } catch (e) {
      if (seq !== hintSeq.current) return
      setError(e instanceof Error ? e.message : '提示获取失败')
    } finally {
      setHintBusy(false)
    }
  }

  const sendFeedback = async (tag: string) => {
    if (!item || feedbackSent) return
    try {
      await api.submitFeedback({
        content: `单词 ${item.headword}：${FEEDBACK_TAGS.find((t) => t.key === tag)?.label || tag}`,
        source: 'card',
        tags: [tag],
        use_ai: false,
      })
      setFeedbackSent(tag)
    } catch {
      /* 反馈失败不影响继续学习 */
    }
  }

  const next = () => {
    hintSeq.current += 1
    answerSeq.current += 1
    setResult(null)
    setRevealed(false)
    setInput('')
    setHint('')
    setHintsUsed(0)
    setFeedbackSent('')
    setError('')
    if (index + 1 >= total) {
      onFinished()
      return
    }
    setIndex((i) => i + 1)
  }

  const canSubmit = useMemo(() => {
    if (!item) return false
    if (item.mode === 'recognize') return true
    return input.trim().length > 0
  }, [item, input])

  const onKeyDown = (e: React.KeyboardEvent) => {
    // 中文输入法组合态按 Enter 是在选词，不能当提交/下一题
    if (e.nativeEvent.isComposing || e.keyCode === 229) return
    const target = e.target as HTMLElement | null
    const tag = target?.tagName || ''
    // 按钮/链接自己处理 Enter 点击，避免和这里重复触发（一次跳两题）
    if (tag === 'BUTTON' || tag === 'A') return
    const editable = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
    if (e.key === 'Enter') {
      e.preventDefault()
      if (revealed) next()
      else if (canSubmit) submit()
      return
    }
    if (e.key === ' ' && !revealed && !editable && item?.mode !== 'recognize' && !input.trim()) {
      e.preventDefault()
      setRevealed(true)
    }
  }

  if (error && !queue) {
    return (
      <div className="page">
        <div className="alert err">{error}</div>
        <button className="btn" onClick={onExit}>返回</button>
      </div>
    )
  }

  if (!queue) {
    return <div className="page"><div className="empty"><span className="spin" />准备今天的队列…</div></div>
  }

  if (total === 0) {
    return (
      <div className="page">
        <div className="empty">
          <div className="big">没有要练的词</div>
          <div>
            {queueMode === 'mistakes'
              ? '没有可练的错题（错题本为空，或今日错题配额已完成）。'
              : queueMode === 'review'
                ? '目前没有到期需要复习的词。'
                : '可能是今天已经清空，或者词本还没导入。'}
          </div>
        </div>
        <button className="btn pri block" onClick={onExit}>返回</button>
      </div>
    )
  }

  if (!item) {
    return (
      <div className="page">
        <div className="empty">
          <div className="big">这一轮做完了</div>
          <div>共 {total} 张卡。</div>
        </div>
        <button className="btn pri block" onClick={onFinished}>看结果</button>
      </div>
    )
  }

  const isSpell = item.mode === 'spell'
  const isDictation = item.mode === 'dictation'
  const isRecall = item.mode === 'recall'
  const isRecognize = item.mode === 'recognize'

  return (
    <div className="page fade-in" ref={pageRef} tabIndex={-1} onKeyDown={onKeyDown} style={{ outline: 'none' }}>
      <div className="page-head">
        <h2>练习</h2>
        <span className="sub">
          {done} / {total}
        </span>
      </div>

      <div className="prog" style={{ marginBottom: 14 }}>
        <i style={{ width: `${(done / total) * 100}%` }} />
      </div>

      <div className="study">
        <div className="study-meta">
          <span>
            <span className={`pill ${item.is_new ? 'new' : 'review'}`}>
              {item.is_new ? '新词' : queueMode === 'mistakes' ? '错题' : '复习'}
            </span>{' '}
            <span className={`pill ${item.mode}`}>{MODE_LABEL[item.mode]}</span>
          </span>
          <span>{MODE_HINT[item.mode]}</span>
        </div>

        {isSpell && (
          <>
            <div className="prompt-zh">
              {item.trans.map((t) => stripPos(t)).filter(Boolean).join('；')}
            </div>
            {item.pos.length > 0 && (
              <div className="prompt-pos">{posLabel(item.pos)}</div>
            )}
            {!revealed && (
              <div className="ipa">
                提示：{item.headword.length} 个字母
                {item.headword.includes(' ') && '（含空格）'}
              </div>
            )}
          </>
        )}

        {isDictation && (
          <>
            {!revealed && (
              <div className="note" style={{ marginBottom: 8 }}>
                听发音，写出你听到的单词（可重复播放）。
              </div>
            )}
            <PlayButton text={item.headword} voice={voice} repeatOptions={[1, 2, 3]} />
            {item.pos.length > 0 && (
              <div className="prompt-pos" style={{ marginTop: 10 }}>
                {posLabel(item.pos)} · {item.headword.length} 个字母
              </div>
            )}
          </>
        )}

        {isRecall && (
          <>
            <div className="prompt-en">{item.headword}</div>
            {item.ipa_uk && <div className="ipa">{item.ipa_uk}</div>}
            <div style={{ marginTop: 10 }}>
              <PlayButton text={item.headword} voice={voice} repeatOptions={[1, 3, 5]} />
            </div>
            {item.pos.length > 0 && (
              <div className="prompt-pos" style={{ marginTop: 10 }}>
                {posLabel(item.pos)}
              </div>
            )}
          </>
        )}

        {isRecognize && (
          <>
            <div className="prompt-en">{item.headword}</div>
            {item.ipa_uk && <div className="ipa">{item.ipa_uk}</div>}
            <div style={{ marginTop: 10 }}>
              <PlayButton text={item.headword} voice={voice} repeatOptions={[1, 3, 5]} />
            </div>
            {!revealed && (
              <div className="note" style={{ marginTop: 14 }}>
                先自己想一下它的意思，再点下面按钮。
              </div>
            )}
          </>
        )}

        {!isRecognize && !revealed && (
          <input
            ref={inputRef}
            type="text"
            className="answer-input"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={isSpell || isDictation ? '输入英文单词…' : '输入中文释义…'}
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            disabled={busy}
          />
        )}

        {isRecognize && !revealed && (
          <div className="grid-4" style={{ marginTop: 20, gap: 8 }}>
            <button className="btn" style={{ background: 'var(--bad-soft)', borderColor: 'var(--bad-line)' }} onClick={() => submit(1)}>完全不认识</button>
            <button className="btn" style={{ background: 'var(--warn-soft)', borderColor: 'var(--warn-line)' }} onClick={() => submit(2)}>有点印象</button>
            <button className="btn" style={{ background: 'var(--accent-soft)', borderColor: 'var(--accent-line)' }} onClick={() => submit(3)}>认识</button>
            <button className="btn" onClick={() => submit(4)}>太简单了</button>
          </div>
        )}

        {result && (
          <div
            className={`feedback ${result.correct ? 'ok' : result.verdict === 'near' || result.verdict === 'partial' ? 'near' : 'bad'}`}
          >
            <span className="big">
              {result.verdict === 'exact' && '✓ 完全正确'}
              {result.verdict === 'variant' && '✓ 词形正确'}
              {result.verdict === 'near' && '△ 接近，再巩固一下'}
              {result.verdict === 'partial' && '△ 部分正确'}
              {result.verdict === 'wrong' && '✗ 这次没答对'}
              {result.verdict === 'self' && (result.rating >= 3 ? '✓ 标记为已掌握' : '△ 标记为不熟')}
            </span>
            {result.detail.hint && <div>{result.detail.hint}</div>}
            {result.detail.missed && result.detail.missed.length > 0 && (
              <div style={{ marginTop: 4 }}>还没答出的义项：{result.detail.missed.join('；')}</div>
            )}
            <div style={{ marginTop: 6, fontSize: 12.5, opacity: 0.8 }}>
              下次复习：{fmtInterval(result.interval_days)} · 稳定性{' '}
              {result.stability ? result.stability.toFixed(1) : '—'} 天
            </div>
          </div>
        )}

        {revealed && (
          <div className="reveal-def">
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 8 }}>
              <span style={{ fontSize: 22, fontWeight: 620 }}>{item.headword}</span>
              <span className="ipa" style={{ margin: 0 }}>
                {item.ipa_uk || item.ipa_us || ''}
              </span>
            </div>
            <div style={{ marginBottom: 12 }}>
              <PlayButton text={item.headword} voice={voice} repeatOptions={[1, 3, 5]} />
            </div>
            {item.trans.map((t, i) => (
              <div className="line" key={i}>{t}</div>
            ))}
            {!isRecognize && (
              <div style={{ marginTop: 10, display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <span style={{ fontSize: 12, color: 'var(--muted)' }}>这个词：</span>
                {FEEDBACK_TAGS.map((t) => (
                  <button
                    key={t.key}
                    className={`chip ${feedbackSent === t.key ? 'on' : ''}`}
                    disabled={Boolean(feedbackSent)}
                    onClick={() => sendFeedback(t.key)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {hint && (
          <div className="alert warn" style={{ marginTop: 12 }}>
            <strong>提示：</strong>{hint}
          </div>
        )}

        <div style={{ marginTop: 18 }}>
          {!revealed ? (
            isRecognize ? null : (
              <div className="row" style={{ gap: 8 }}>
                <button
                  className="btn pri"
                  style={{ flex: 2 }}
                  disabled={!canSubmit || busy}
                  onClick={() => submit()}
                >
                  {busy ? <><span className="spin" />判分中</> : '提交'}
                </button>
                <button className="btn" style={{ flex: 1 }} disabled={busy || hintBusy} onClick={askHint}>
                  {hintBusy ? <><span className="spin" />想提示</> : 'AI 帮我想'}
                </button>
                <button className="btn" style={{ flex: 1 }} disabled={busy} onClick={() => setRevealed(true)}>
                  看答案
                </button>              </div>
            )
          ) : (
            <div className="row" style={{ gap: 8 }}>
              <button className="btn pri" style={{ flex: 2 }} onClick={next}>
                继续
              </button>
              <button className="btn" style={{ flex: 1 }} onClick={onExit}>
                退出
              </button>
            </div>
          )}
        </div>

        <div className="kbd-hint">
          <span><kbd>Enter</kbd> 提交 / 下一张</span>
          <span><kbd>Space</kbd> 看答案</span>
          <span><kbd>Esc</kbd> 退出</span>
        </div>
      </div>

      {error && <div className="alert err" style={{ marginTop: 12 }}>{error}</div>}
    </div>
  )
}
