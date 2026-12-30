import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { MistakeSummary, WordDetailAI } from '../types'
import { fmtDate } from '../lib'
import PlayButton from '../components/PlayButton'

interface Props {
  voice: string
  wordbookId?: string
  onStartMistakes: () => void
  onOpenSentences: () => void
}

const MODE_LABEL: Record<string, string> = {
  spell: '拼写',
  recall: '回忆',
  dictation: '听写',
  recognize: '认词',
}

export default function MistakesPage({ voice, wordbookId, onStartMistakes, onOpenSentences }: Props) {
  const [data, setData] = useState<MistakeSummary | null>(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<number | null>(null)
  const [card, setCard] = useState<WordDetailAI | null>(null)
  const [cardBusy, setCardBusy] = useState(false)
  const cardSeq = useRef(0)
  const [quiz, setQuiz] = useState<{ word: string; items: { kind: string; stem: string; answer: string; explanation: string }[]; engine: string } | null>(null)
  const [quizAnswers, setQuizAnswers] = useState<Record<number, string>>({})
  const [quizRevealed, setQuizRevealed] = useState<Record<number, boolean>>({})
  const [quizBusy, setQuizBusy] = useState(false)
  const quizRef = useRef<HTMLDivElement>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setData(await api.mistakes(wordbookId))
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }, [wordbookId])

  useEffect(() => {
    load()
  }, [load])

  const openCard = async (wordId: number) => {
    const seq = ++cardSeq.current
    setSelected(wordId)
    setCard(null)
    setQuiz(null)
    setCardBusy(true)
    try {
      const res = await api.wordCard(wordId, false, wordbookId)
      if (seq !== cardSeq.current) return
      setCard(res)
    } catch (e) {
      if (seq !== cardSeq.current) return
      setErr(e instanceof Error ? e.message : '获取词卡失败')
    } finally {
      if (seq === cardSeq.current) setCardBusy(false)
    }
  }

  const doQuiz = async (w: { headword: string; trans: string[]; exchange?: string | null }) => {
    setQuizBusy(true)
    setQuizRevealed({})
    setQuizAnswers({})
    try {
      const r = await api.quiz({
        word: w.headword, trans: w.trans, pos: [], exchange: w.exchange || '',
      })
      setQuiz({ word: w.headword, items: r.items, engine: r.engine })
      setTimeout(() => quizRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '出题失败')
    } finally {
      setQuizBusy(false)
    }
  }

  if (!data) {
    return (
      <div className="page">
        {loading && !err && <div className="empty"><span className="spin" />统计错题…</div>}
        {err && (
          <>
            <div className="alert err">{err}</div>
            <button className="btn" onClick={load}>重试</button>
          </>
        )}
      </div>
    )
  }

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>错题本</h2>
        <span className="sub">错词 {data.counts.words} · 不熟 {data.counts.weak} · 低分句 {data.counts.sentences}</span>
      </div>

      {err && <div className="alert err">{err}</div>}

      <div className="card">
        <div className="row" style={{ alignItems: 'center', flexWrap: 'wrap' }}>
          <button className="btn pri" onClick={onStartMistakes} disabled={data.counts.words === 0}>
            错题专项重练（{data.counts.words} 词）
          </button>
          <button className="btn" onClick={onOpenSentences} disabled={data.sentences.length === 0}>
            去练低分句子（{data.sentences.length} 句）
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">拼写 / 回忆出错的词</div>
        {data.words.length === 0 && <div className="note">还没有错词。错过的词会自动收进这里。</div>}
        <div className="list">
          {data.words.map((w) => (
            <div key={w.word_id} style={{ borderBottom: '1px solid var(--line-soft)', padding: '10px 13px' }}>
              <div className="list-item" style={{ border: 0, padding: 0 }}>
                <span className="w" onClick={() => openCard(w.word_id)}>{w.headword}</span>
                <span className="m">{w.trans.join('；')}</span>
                <span className="tag red">错 {w.wrong_times || w.lapses}</span>
                <button className="btn sm" disabled={quizBusy} onClick={() => doQuiz({ headword: w.headword, trans: w.trans, exchange: w.exchange })}>
                  出题
                </button>
                <button className="btn sm" onClick={() => openCard(w.word_id)}>AI 精讲</button>
                <PlayButton text={w.headword} voice={voice} compact />
              </div>
              {w.last_wrong_answer && (
                <div className="note" style={{ marginTop: 4 }}>
                  上次答错：{w.last_wrong_answer}
                  {w.last_wrong_mode ? `（${MODE_LABEL[w.last_wrong_mode] || '作答'}）` : ''}
                </div>
              )}
              {selected === w.word_id && (
                <div className="alert ok" style={{ marginTop: 10 }}>
                  {cardBusy && <><span className="spin" />生成精讲…</>}
                  {card && card.engine === 'ai' && (
                    <>
                      <div><strong>核心义项：</strong>{card.core_sense}</div>
                      {card.collocations?.length > 0 && <div><strong>高频搭配：</strong>{card.collocations.join(' / ')}</div>}
                      {card.example && <div><strong>例句：</strong>{card.example} {card.example_zh && `（${card.example_zh}）`}</div>}
                      {card.confusable?.length > 0 && (
                        <div><strong>易混词：</strong>{card.confusable.map((c) => `${c.word}（${c.diff}）`).join('；')}</div>
                      )}
                      {card.mnemonic && <div><strong>记忆钩子：</strong>{card.mnemonic}</div>}
                    </>
                  )}
                  {card && card.engine !== 'ai' && card.local && (
                    <>
                      <div>AI 精讲暂不可用，以下为本地词库信息：</div>
                      <div><strong>核心义项：</strong>{card.local.core_sense}</div>
                      {card.local.all_senses.length > 1 && <div><strong>全部义项：</strong>{card.local.all_senses.join('；')}</div>}
                      {card.local.forms.length > 0 && (
                        <div><strong>词形变化：</strong>{card.local.forms.map((f) => `${f.tag}:${f.form}`).join(' / ')}</div>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      {data.weak.length > 0 && (
        <div className="card">
          <div className="card-title">不熟的词（记忆稳定性低）</div>
          <div className="list">
            {data.weak.map((w) => (
              <div className="list-item" key={w.word_id}>
                <span className="w" style={{ cursor: 'default' }}>{w.headword}</span>
                <span className="m">{w.trans.join('；')}</span>
                <span className="tag grey">稳定性 {w.stability?.toFixed(1) ?? '—'} 天</span>
                <PlayButton text={w.headword} voice={voice} compact />
              </div>
            ))}
          </div>
        </div>
      )}

      {data.sentences.length > 0 && (
        <div className="card">
          <div className="card-title">低分句子</div>
          <div className="list">
            {data.sentences.map((s) => (
              <div className="list-item" key={s.id} style={{ alignItems: 'flex-start' }}>
                <span className="m" style={{ whiteSpace: 'normal' }}>{s.en}</span>
                <span className="tag red">最好 {s.best_score != null ? Math.round(s.best_score) : '—'}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {data.missed_senses.length > 0 && (
        <div className="card">
          <div className="card-title">漏义项记录（最近）</div>
          <div className="list">
            {data.missed_senses.slice(0, 10).map((m, i) => (
              <div className="list-item" key={i}>
                <span className="m" style={{ whiteSpace: 'normal' }}>
                  {m.headword ? `${m.headword} · ` : ''}你的答案：{m.answer || '（空）'}
                </span>
                <span className="tag grey">{m.verdict === 'partial' ? '部分正确' : '接近'}</span>
                <span className="tag grey">{fmtDate(m.at)}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {(quiz || quizBusy) && (
        <div className="card" ref={quizRef}>
          <div className="card-title">专项练习{quiz ? `：${quiz.word}（${quiz.engine === 'ai' ? 'AI 出题' : '本地出题'}）` : ''}</div>
          {quizBusy && <div className="empty"><span className="spin" />出题中…</div>}
          {quiz?.items.map((it, i) => (
            <div key={i} style={{ marginBottom: 14 }}>
              <div style={{ fontWeight: 500, marginBottom: 6 }}>{i + 1}. {it.stem}</div>
              <div className="row">
                <input
                  type="text"
                  value={quizAnswers[i] || ''}
                  onChange={(e) => setQuizAnswers({ ...quizAnswers, [i]: e.target.value })}
                  placeholder="写出答案…"
                  disabled={quizRevealed[i]}
                />
                <button
                  className="btn sm"
                  style={{ flex: 'none' }}
                  onClick={() => setQuizRevealed({ ...quizRevealed, [i]: true })}
                >
                  对答案
                </button>
              </div>
              {quizRevealed[i] && (
                <div className="note" style={{ marginTop: 6 }}>
                  参考答案：<strong>{it.answer}</strong>
                  {quizAnswers[i]?.trim() && (
                    quizAnswers[i].trim().toLowerCase() === it.answer.toLowerCase()
                      ? ' · 正确'
                      : ' · 不一致，再想想'
                  )}
                  {it.explanation && <div>{it.explanation}</div>}
                </div>
              )}
            </div>
          ))}
          {quiz && <div className="note">目标词：{quiz.word}</div>}
        </div>
      )}
    </div>
  )
}
