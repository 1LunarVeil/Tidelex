import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Settings, SystemStatus, Today, Wordbook } from './types'
import { COPY } from './copy'
import TodayPage from './pages/Today'
import PlanPage from './pages/Plan'
import StudyPage from './pages/Study'
import WordbankPage from './pages/Wordbank'
import MistakesPage from './pages/Mistakes'
import ReviewPage from './pages/Review'
import TranslatePage from './pages/Translate'
import SentencesPage from './pages/Sentences'
import HelpPage from './pages/Help'
import SettingsPage from './pages/Settings'
import ChatPanel from './pages/Chat'

type Tab =
  | 'today' | 'plan' | 'study' | 'wordbank' | 'mistakes' | 'sentences'
  | 'translate' | 'review' | 'help' | 'settings'

const NAV: { key: Tab; label: string; ico: string }[] = [
  { key: 'today', label: COPY.nav.today, ico: '◐' },
  { key: 'plan', label: COPY.nav.plan, ico: '◈' },
  { key: 'wordbank', label: COPY.nav.wordbank, ico: '▤' },
  { key: 'mistakes', label: COPY.nav.mistakes, ico: '✗' },
  { key: 'sentences', label: COPY.nav.sentences, ico: '¶' },
  { key: 'translate', label: COPY.nav.translate, ico: '⇄' },
  { key: 'review', label: COPY.nav.review, ico: '◔' },
  { key: 'help', label: COPY.nav.help, ico: '?' },
  { key: 'settings', label: COPY.nav.settings, ico: '⚙' },
]

export interface StudyStart {
  mode: 'mixed' | 'review' | 'mistakes'
  limit?: number
  focus?: string
}

export default function App() {
  const [tab, setTab] = useState<Tab>('today')
  const [settings, setSettings] = useState<Settings>({})
  const [books, setBooks] = useState<Wordbook[]>([])
  const [today, setToday] = useState<Today | null>(null)
  const [sys, setSys] = useState<SystemStatus | null>(null)
  const [booting, setBooting] = useState(true)
  const [bootError, setBootError] = useState('')
  const [notice, setNotice] = useState('')
  const [studyStart, setStudyStart] = useState<StudyStart>({ mode: 'mixed' })
  const [chatOpen, setChatOpen] = useState(true)
  const [autoBuild, setAutoBuild] = useState(false)
  const [pageContext, setPageContext] = useState<{ word?: string; sentence?: string }>({})

  const wordbookId = settings.active_wordbook || 'kaoyan-5500'
  const wordbookName = books.find((b) => b.id === wordbookId)?.name || wordbookId

  const bootedRef = useRef(false)
  const refresh = useCallback(async () => {
    // 运行期刷新各接口独立处理：单个接口失败不卸载当前页面/练习/表单
    const [s, b, t, st] = await Promise.allSettled([
      api.settings(),
      api.wordbooks(),
      api.today(),
      api.systemStatus(),
    ])
    const errors: string[] = []
    if (s.status === 'fulfilled') setSettings(s.value)
    else errors.push('设置')
    if (b.status === 'fulfilled') setBooks(b.value.items)
    else errors.push('词库')
    if (t.status === 'fulfilled') setToday(t.value)
    else errors.push('今日进度')
    if (st.status === 'fulfilled') setSys(st.value)
    else errors.push('系统状态')
    if (errors.length) {
      const msg = `部分数据刷新失败（${errors.join('、')}），已保留当前界面`
      setNotice(msg)
      if (!bootedRef.current) setBootError('本地服务没有响应，请重新打开应用')
    } else {
      setNotice('')
      setBootError('')
    }
    bootedRef.current = true
    setBooting(false)
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || tab !== 'study') return
      // 焦点在 AI 助教输入框内时，Esc 不应退出练习
      const t = e.target as HTMLElement | null
      if (t && t.closest && t.closest('.chat-col')) return
      setTab('today')
      refresh()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [tab, refresh])

  const selectWordbook = async (id: string): Promise<boolean> => {
    try {
      await api.saveSettings({ active_wordbook: id })
    } catch (e) {
      setNotice(`切换词本失败：${e instanceof Error ? e.message : '未知错误'}`)
      return false
    }
    setSettings((prev) => ({ ...prev, active_wordbook: id }))
    await refresh()
    return true
  }

  const startStudy = (start: StudyStart) => {
    setStudyStart(start)
    setTab('study')
  }

  const finishSession = () => {
    setTab('today')
    refresh()
  }

  if (booting) {
    return (
      <div style={{ display: 'grid', placeItems: 'center', height: '100%' }}>
        <div className="note"><span className="spin" />启动中…</div>
      </div>
    )
  }

  if (bootError) {
    return (
      <div style={{ display: 'grid', placeItems: 'center', height: '100%', padding: 24 }}>
        <div className="card" style={{ maxWidth: 460 }}>
          <div className="card-title">无法连接本地服务</div>
          <div className="alert err">{bootError}</div>
          <div className="note" style={{ marginBottom: 12 }}>
            请重新打开应用；如果是从源码运行，请确认本地服务已启动。
          </div>
          <button className="btn pri block" onClick={refresh}>重试</button>
        </div>
      </div>
    )
  }

  const aiReady = sys?.ai?.active
    ? Object.values(sys.ai.active).some((r) => r.provider && r.model)
    : false

  return (
    <div className={`shell ${chatOpen ? '' : 'chat-collapsed'}`}>
      {notice && (
        <div className="toast-bar" role="status">
          <span>{notice}</span>
          <button className="btn sm" onClick={() => setNotice('')}>关闭</button>
        </div>
      )}
      <aside className="sidebar">
        <div className="brand">
          <h1>{COPY.appName}</h1>
          <span>{COPY.tagline}</span>
        </div>

        {NAV.map((n) => (
          <button
            key={n.key}
            className={`nav-item ${tab === n.key ? 'on' : ''}`}
            onClick={() => {
              setTab(n.key)
              setPageContext({})
              if (n.key === 'today') refresh()
            }}
          >
            <span className="ico">{n.ico}</span>
            {n.label}
            {n.key === 'today' && today && today.due > 0 && (
              <span className="badge">{today.due}</span>
            )}
          </button>
        ))}

        <button
          className={`nav-item ${chatOpen ? 'on' : ''}`}
          onClick={() => setChatOpen((v) => !v)}
          title={chatOpen ? '收起右侧 AI 助教' : '展开右侧 AI 助教'}
        >
          <span className="ico">✦</span>
          {COPY.nav.chat}
          <span className={`tag ${aiReady ? '' : 'grey'}`} style={{ marginLeft: 'auto' }}>
            {aiReady ? 'AI' : '规则'}
          </span>
        </button>

        <div className="sidebar-foot">
          {today && (
            <>
              已学 {today.learned} / {today.total}
              <br />
              连续 {today.streak} 天
              {today.projection.days_until_exam !== null && today.projection.days_until_exam > 0 && (
                <> · 距考试 {today.projection.days_until_exam} 天</>
              )}
              <br />
              <span className={`tag ${aiReady ? '' : 'grey'}`} style={{ marginTop: 4 }}>
                {aiReady ? COPY.status.aiReady : COPY.status.aiRuleOnly}
              </span>
            </>
          )}
        </div>
      </aside>

      <main className="main">
        {tab === 'today' && (
          <TodayPage
            wordbookId={wordbookId}
            wordbookName={wordbookName}
            hasWordbooks={books.length > 0}
            onStart={() => startStudy({ mode: 'mixed' })}
            onOpenWordbank={(build) => {
              setAutoBuild(Boolean(build))
              setTab('wordbank')
            }}
            onOpenPlan={() => setTab('plan')}
          />
        )}

        {tab === 'plan' && (
          <PlanPage
            wordbookId={wordbookId}
            onStart={(mode, limit, focus) => startStudy({ mode, limit, focus })}
            onOpenSentences={() => setTab('sentences')}
            onChanged={refresh}
          />
        )}

        {tab === 'study' && (
          <StudyPage
            wordbookId={wordbookId}
            voice={settings.tts_voice || 'en-US-AriaNeural'}
            autoAudio={settings.auto_audio === '1'}
            queueMode={studyStart.mode}
            focus={studyStart.focus}
            limit={studyStart.limit}
            onFinished={finishSession}
            onExit={() => {
              setTab('today')
              refresh()
            }}
            onContext={(word) => setPageContext({ word })}
          />
        )}

        {tab === 'wordbank' && (
          <WordbankPage
            wordbookId={wordbookId}
            onSelectWordbook={selectWordbook}
            voice={settings.tts_voice || 'en-US-AriaNeural'}
            autoBuild={autoBuild}
            onAutoBuildConsumed={() => setAutoBuild(false)}
          />
        )}

        {tab === 'mistakes' && (
          <MistakesPage
            voice={settings.tts_voice || 'en-US-AriaNeural'}
            wordbookId={wordbookId}
            onStartMistakes={() => startStudy({ mode: 'mistakes' })}
            onOpenSentences={() => setTab('sentences')}
          />
        )}

        {tab === 'translate' && (
          <TranslatePage
            voice={settings.tts_voice || 'en-US-AriaNeural'}
            onContext={(sentence) => setPageContext({ sentence })}
          />
        )}

        {tab === 'sentences' && (
          <SentencesPage
            voice={settings.tts_voice || 'en-US-AriaNeural'}
            onContext={(sentence) => setPageContext({ sentence })}
          />
        )}

        {tab === 'review' && (
          <ReviewPage wordbookId={wordbookId} onOpenWord={() => setTab('mistakes')} />
        )}

        {tab === 'help' && <HelpPage />}

        {tab === 'settings' && (
          <SettingsPage
            onSettingsSaved={(s) => {
              setSettings(s)
              refresh()
            }}
            onOpenHelp={() => setTab('help')}
          />
        )}
      </main>

      <ChatPanel
        open={chatOpen}
        onToggle={() => setChatOpen((v) => !v)}
        onOpenSettings={() => setTab('settings')}
        context={{
          page: tab,
          wordbook: wordbookName,
          word: pageContext.word,
          sentence: pageContext.sentence,
          today: today ? { due: today.due, unseen: today.unseen, streak: today.streak } : undefined,
        }}
      />
    </div>
  )
}
