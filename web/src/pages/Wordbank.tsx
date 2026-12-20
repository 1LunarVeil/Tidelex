import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { BuildStatus, BuiltinWordbook, OnlineCatalog, OnlineWordbook, Word, Wordbook, WordDetailAI } from '../types'
import PlayButton from '../components/PlayButton'
import { COPY } from '../copy'

interface Props {
  wordbookId: string
  onSelectWordbook: (id: string) => void | Promise<void>
  voice: string
  autoBuild?: boolean
  onAutoBuildConsumed?: () => void
}

export default function WordbankPage({ wordbookId, onSelectWordbook, voice, autoBuild, onAutoBuildConsumed }: Props) {
  const [books, setBooks] = useState<Wordbook[]>([])
  const [builtin, setBuiltin] = useState<BuiltinWordbook[]>([])
  const [online, setOnline] = useState<OnlineCatalog | null>(null)
  const [onlineBusyId, setOnlineBusyId] = useState('')
  const [onlineErr, setOnlineErr] = useState('')
  const [build, setBuild] = useState<BuildStatus | null>(null)
  const [words, setWords] = useState<Word[]>([])
  const [total, setTotal] = useState(0)
  const [q, setQ] = useState('')
  const [state, setState] = useState('all')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const [pasteText, setPasteText] = useState('')
  const [pasteName, setPasteName] = useState('')
  const [detail, setDetail] = useState<Word | null>(null)
  const [card, setCard] = useState<WordDetailAI | null>(null)
  const [cardBusy, setCardBusy] = useState(false)
  const pollRef = useRef<number | null>(null)
  const autoStarted = useRef(false)

  const loadBooks = useCallback(async () => {
    // 三个接口互不阻塞：在线目录失败不应拖垮本地词本/内置词本展示
    const [b, bi, onl] = await Promise.allSettled([
      api.wordbooks(), api.builtinWordbooks(), api.onlineWordbooks(),
    ])
    if (b.status === 'fulfilled') setBooks(b.value.items)
    if (bi.status === 'fulfilled') setBuiltin(bi.value.items)
    if (onl.status === 'fulfilled') {
      setOnline(onl.value)
      setOnlineErr('')
    } else {
      const reason = onl.reason
      setOnlineErr(reason instanceof Error ? reason.message : '在线词本目录加载失败，请检查网络后重试')
    }
  }, [])

  const retryOnline = () => {
    setOnlineErr('')
    api.onlineWordbooks()
      .then((onl) => setOnline(onl))
      .catch((e) => setOnlineErr(e instanceof Error ? e.message : '在线词本目录加载失败'))
  }

  const loadWords = useCallback(async () => {
    try {
      const r = await api.words({ q, wordbook_id: wordbookId, state, limit: 200 })
      setWords(r.items)
      setTotal(r.total)
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '加载失败')
    }
  }, [q, wordbookId, state])

  useEffect(() => {
    loadBooks().catch(() => {})
    api.buildStatus().then(setBuild).catch(() => {})
  }, [loadBooks])

  useEffect(() => {
    const t = setTimeout(loadWords, 220)
    return () => clearTimeout(t)
  }, [loadWords])

  const stopPolling = () => {
    if (pollRef.current) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  const startPolling = useCallback(() => {
    stopPolling()
    pollRef.current = window.setInterval(async () => {
      try {
        const st = await api.buildStatus()
        setBuild(st)
        if (!st.running) {
          stopPolling()
          if (st.status === 'done') {
            setMsg(st.message)
            await loadBooks()
            await loadWords()
          } else if (st.status === 'failed') {
            setMsg(`构建失败：${st.error || '未知错误'}`)
          } else if (st.status === 'cancelled') {
            setMsg('已取消构建')
          }
        }
      } catch {
        stopPolling()
      }
    }, 600)
  }, [loadBooks, loadWords])

  useEffect(() => stopPolling, [])

  const startBuild = useCallback(async () => {
    setMsg('')
    try {
      const st = await api.buildStart()
      setBuild(st)
      startPolling()
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '启动失败')
    }
  }, [startPolling])

  useEffect(() => {
    if (autoBuild && !autoStarted.current && !build?.running) {
      autoStarted.current = true
      onAutoBuildConsumed?.()
      startBuild()
    }
  }, [autoBuild, build, onAutoBuildConsumed, startBuild])

  const cancelBuild = async () => {
    try {
      await api.buildCancel()
    } catch {
      /* 忽略 */
    }
  }

  const doLoadBuiltin = async (id: string, reload = false) => {
    setBusy(true)
    setMsg('')
    try {
      const r = await api.loadBuiltin(id, reload)
      const ok = r.loaded.filter((x) => !x.error)
      const failed = r.loaded.filter((x) => x.error)
      if (ok.length) {
        setMsg(`导入完成：${ok.map((x) => `${x.id} ${x.total} 词`).join('，')}`)
      } else if (failed.length) {
        setMsg(failed.map((x) => x.error).join('；'))
      }
      await loadBooks()
      await loadWords()
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  const doDownloadOnline = async (item: OnlineWordbook) => {
    setOnlineBusyId(item.id)
    setBusy(true)
    setOnlineErr('')
    setMsg('')
    try {
      const r = await api.downloadOnlineWordbook(item.id)
      setMsg(`已下载「${r.name}」：${r.total} 词（来源 ${r.source}，${r.license}），已加入本地词本`)
      try {
        await loadBooks()
      } catch {
        /* 刷新列表失败不改变已导入的事实 */
      }
      try {
        await onSelectWordbook(r.id)
      } catch (e) {
        setMsg(`词本已导入，但切换当前词本失败：${e instanceof Error ? e.message : '未知错误'}`)
      }
    } catch (e) {
      setOnlineErr(e instanceof Error ? e.message : '下载失败，请检查网络连接')
    } finally {
      setOnlineBusyId('')
      setBusy(false)
    }
  }

  const doDeleteBook = async (book: Wordbook) => {
    if (!confirm(`删除本地词本「${book.name}」？\n学习记录会保留；之后可以在「在线词本」重新下载。`)) return
    setBusy(true)
    setMsg('')
    try {
      const r = await api.deleteWordbook(book.id)
      setMsg(`已删除「${book.name}」${r.active_wordbook ? `，当前词本已切换` : ''}`)
      await loadBooks()
      await loadWords()
      if (book.id === wordbookId && r.active_wordbook) {
        await onSelectWordbook(r.active_wordbook)
      }
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '删除失败')
    } finally {
      setBusy(false)
    }
  }

  const doPasteImport = async () => {
    const entries = pasteText
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line && !line.startsWith('#'))
      .map((line) => {
        const sep = line.includes('|') ? '|' : line.includes('\t') ? '\t' : null
        if (sep) {
          const i = line.indexOf(sep)
          return {
            headword: line.slice(0, i).trim(),
            trans: line.slice(i + 1).split(/[;；]/).map((s) => s.trim()).filter(Boolean),
          }
        }
        const m = line.match(/^(\S+)\s+(.+)$/)
        return m
          ? { headword: m[1], trans: m[2].split(/[;；]/).map((s) => s.trim()).filter(Boolean) }
          : null
      })
      .filter((x): x is { headword: string; trans: string[] } => !!x && !!x.headword && x.trans.length > 0)

    if (!entries.length) {
      setMsg('没有解析出词条。格式：word|释义，每行一个')
      return
    }
    setBusy(true)
    try {
      const id = `user-${Date.now()}`
      const r = await api.importText({
        id,
        name: pasteName.trim() || `我的词表 ${new Date().toLocaleDateString()}`,
        description: '手动粘贴导入',
        entries,
      })
      setMsg(`导入 ${r.total} 个词。已切换到该词本。`)
      setPasteText('')
      setPasteName('')
      await loadBooks()
      onSelectWordbook(r.id)
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '导入失败')
    } finally {
      setBusy(false)
    }
  }

  const doUpload = async (file: File) => {
    setBusy(true)
    setMsg('')
    try {
      const r = await api.uploadWordbook(file, file.name.replace(/\.[^.]+$/, ''))
      setMsg(`导入 ${r.total} 个词。已切换到该词本。`)
      await loadBooks()
      onSelectWordbook(r.id)
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '上传失败')
    } finally {
      setBusy(false)
    }
  }

  const openDetail = async (w: Word) => {
    setDetail(w)
    setCard(null)
    try {
      const full = await api.word(w.id)
      setDetail(full)
    } catch {
      /* 用列表里的数据 */
    }
  }

  const loadCard = async (wordId: number) => {
    setCardBusy(true)
    try {
      setCard(await api.wordCard(wordId))
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '获取词卡失败')
    } finally {
      setCardBusy(false)
    }
  }

  const buildProgress = build?.running ? build.progress : 0

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>词库</h2>
        <span className="sub">共 {total} 条匹配</span>
      </div>

      {msg && <div className="alert ok">{msg}</div>}

      <div className="card">
        <div className="card-title">当前词本</div>
        <div className="chips">
          {books.map((b) => (
            <span key={b.id} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <button
                className={`chip ${b.id === wordbookId ? 'on' : ''}`}
                onClick={() => onSelectWordbook(b.id)}
              >
                {b.name}
                <span style={{ opacity: 0.6, marginLeft: 5 }}>{b.real_count}</span>
                {b.kind === 'online' && <span className="tag grey" style={{ marginLeft: 5 }}>在线</span>}
              </button>
              <button
                className="btn sm ghost"
                title={`删除本地词本「${b.name}」`}
                disabled={busy}
                onClick={() => doDeleteBook(b)}
              >
                ✕
              </button>
            </span>
          ))}
        </div>
        {books.length === 0 && (
          <div className="note">还没有词本。可以从下方「在线词本」下载，或导入自己的词表。</div>
        )}
      </div>

      <div className="card">
        <div className="card-title">在线词本</div>
        <div className="note" style={{ marginBottom: 10 }}>
          联网时可直接选择词本下载到本机；下载后离线可用，已校验文件哈希。已下载的词本会进入上方「当前词本」，并从下方列表移除。
        </div>
        {onlineErr && (
          <div className="alert err" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ flex: 1 }}>{onlineErr}</span>
            <button className="btn sm" onClick={retryOnline}>重试</button>
          </div>
        )}
        <div className="list">
          {(online?.items || []).filter((it) => !it.installed).map((it) => (
            <div className="list-item" key={it.id}>
              <span className="tag blue" style={{ minWidth: 42, textAlign: 'center' }}>{it.category}</span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 550 }}>
                  {it.name}
                  <span style={{ marginLeft: 8, fontSize: 12, color: 'var(--muted)' }}>{it.words} 词 · {(it.size / 1024).toFixed(0)} KB</span>
                </div>
                <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 2 }}>{it.description}</div>
              </div>
              <button
                className="btn sm"
                disabled={Boolean(onlineBusyId)}
                onClick={() => doDownloadOnline(it)}
              >
                {onlineBusyId === it.id ? '下载中…' : '下载'}
              </button>
            </div>
          ))}
          {online?.items?.length ? (
            online.items.every((it) => it.installed) && (
              <div className="list-item"><span className="note">在线词本已全部下载到本地，可在上方「当前词本」中查看和使用。</span></div>
            )
          ) : (
            <div className="list-item"><span className="note">暂无在线词本目录</span></div>
          )}
        </div>
        <div className="note" style={{ marginTop: 8 }}>
          词本数据来自 qwerty-learner（{online?.license || 'GPL-3.0'}），由你主动下载到本机，本软件不再分发。
        </div>
      </div>

      <div className="card">
        <div className="card-title">内置词本</div>
        <div className="note" style={{ marginBottom: 10 }}>
          通过「下载 ECDICT 并构建词本」在本地生成；已导入的词本会出现在上方「当前词本」。
          四级/六级等与在线词本相同的词本统一从「在线词本」下载，不在这里重复出现。
        </div>
        {builtin.length > 0 ? (
          <div className="list">
            {builtin.map((b) => (
              <div className="list-item" key={b.id}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontWeight: 550 }}>
                    {b.name}
                    <span className="tag" style={{ marginLeft: 8 }}>{b.count} 词</span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 2 }}>{b.description}</div>
                </div>
                <button className="btn sm" disabled={busy} onClick={() => doLoadBuiltin(b.id)}>
                  导入
                </button>
              </div>
            ))}
          </div>
        ) : (
          <div className="note">尚未生成内置词本。可下载 ECDICT 在本地构建（需要联网，约 200MB）。</div>
        )}

        <div style={{ marginTop: 12 }}>
          {build?.running ? (
            <div>
              <div className="prog" style={{ marginBottom: 6 }}>
                <i style={{ width: `${buildProgress}%` }} />
              </div>
              <div className="note">{build.message}（{Math.round(buildProgress)}%）</div>
              <button className="btn sm" style={{ marginTop: 8 }} onClick={cancelBuild}>取消</button>
            </div>
          ) : (
            <button className="btn" onClick={startBuild}>
              {COPY.labels.buildWordbook}
            </button>
          )}
          {build?.status === 'failed' && (
            <div className="alert err" style={{ marginTop: 10 }}>构建失败：{build.error}，可重试。</div>
          )}
          <div className="note" style={{ marginTop: 8 }}>
            数据来源 ECDICT（MIT），下载校验 SHA-256；生成词本保存在本机数据目录，可离线使用。
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-title">导入自己的词表</div>
        <div className="row" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ flex: 1, marginBottom: 8 }}>
            <label>词本名称</label>
            <input
              type="text"
              value={pasteName}
              onChange={(e) => setPasteName(e.target.value)}
              placeholder="例如：真题高频词"
            />
          </div>
          <div className="field" style={{ flex: 1, marginBottom: 8 }}>
            <label>上传文件（txt / csv / xlsx / json）</label>
            <input
              type="file"
              accept=".txt,.csv,.xlsx,.xlsm,.json"
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) doUpload(f)
                e.target.value = ''
              }}
              disabled={busy}
            />
          </div>
        </div>
        <div className="field">
          <label>或者直接粘贴（每行 <code>word|释义</code>）</label>
          <textarea
            rows={4}
            value={pasteText}
            onChange={(e) => setPasteText(e.target.value)}
            placeholder={'abandon|放弃，抛弃\nabstract|adj. 抽象的;n. 摘要'}
          />
        </div>
        <button className="btn" disabled={busy || !pasteText.trim()} onClick={doPasteImport}>
          导入粘贴内容
        </button>
        <div className="note" style={{ marginTop: 8 }}>
          同名单词会更新释义，保留已有学习进度。
        </div>
      </div>

      <div className="card">
        <div className="row" style={{ marginBottom: 12, alignItems: 'center' }}>
          <input
            type="text"
            placeholder="搜索单词或释义"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            style={{ flex: 2 }}
          />
          <select value={state} onChange={(e) => setState(e.target.value)} style={{ flex: 1 }}>
            <option value="all">全部</option>
            <option value="new">未学</option>
            <option value="learning">已学</option>
            <option value="due">待复习</option>
            <option value="wrong">错过的</option>
          </select>
        </div>

        <div className="list" style={{ maxHeight: 420, overflowY: 'auto' }}>
          {words.map((w) => (
            <div className="list-item" key={w.id}>
              <span className="w" onClick={() => openDetail(w)}>
                {w.headword}
              </span>
              <span className="m">{w.trans.join('；')}</span>
              {w.wrong_n > 0 && <span className="tag red">错{w.wrong_n}</span>}
              <PlayButton text={w.headword} voice={voice} compact />
            </div>
          ))}
          {words.length === 0 && (
            <div className="list-item"><span className="note">没有匹配的词</span></div>
          )}
        </div>
      </div>

      {detail && (
        <div className="card" style={{ borderColor: 'var(--accent-line)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
            <div>
              <div style={{ fontSize: 26, fontWeight: 620 }}>{detail.headword}</div>
              <div className="ipa">{detail.ipa_uk || detail.ipa_us || ''}</div>
            </div>
            <div className="row" style={{ flex: 'none', gap: 6 }}>
              <PlayButton text={detail.headword} voice={voice} compact />
              <button className="btn sm" disabled={cardBusy} onClick={() => loadCard(detail.id)}>
                {cardBusy ? '生成中…' : 'AI 精讲'}
              </button>
              <button className="btn ghost icon" onClick={() => { setDetail(null); setCard(null) }}>✕</button>
            </div>
          </div>
          <div style={{ marginTop: 12 }}>
            {detail.trans.map((t, i) => (
              <div key={i} style={{ marginBottom: 4 }}>{t}</div>
            ))}
          </div>
          {detail.exchange && (
            <div className="note" style={{ marginTop: 10 }}>词形：{detail.exchange}</div>
          )}
          <div className="note" style={{ marginTop: 6 }}>
            词频排名 {detail.freq_rank ?? '—'}
            {detail.stability ? ` · 记忆稳定性 ${detail.stability.toFixed(1)} 天` : ''}
          </div>

          {card && card.engine === 'ai' && (
            <div className="alert ok" style={{ marginTop: 12, whiteSpace: 'pre-wrap' }}>
              {card.core_sense && <div><strong>核心义项：</strong>{card.core_sense}</div>}
              {card.collocations?.length > 0 && <div><strong>高频搭配：</strong>{card.collocations.join(' / ')}</div>}
              {card.example && <div><strong>例句：</strong>{card.example} {card.example_zh && `（${card.example_zh}）`}</div>}
              {card.confusable?.length > 0 && (
                <div><strong>易混词：</strong>{card.confusable.map((c) => `${c.word}（${c.diff}）`).join('；')}</div>
              )}
              {card.mnemonic && <div><strong>记忆钩子：</strong>{card.mnemonic}</div>}
            </div>
          )}
          {card && card.engine !== 'ai' && card.local && (
            <div className="alert warn" style={{ marginTop: 12 }}>
              AI 精讲暂不可用，以下为本地词库信息：{card.local.core_sense}
              {card.local.all_senses.length > 1 && `；全部义项：${card.local.all_senses.join('；')}`}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
