/** 朗读控件：常速 / 慢速 / 循环 N 遍。
 *
 *  单词卡和长难句共用这个组件——两处需求一样：
 *  先听清，再跟读，所以要有慢速和循环。
 */

import { useEffect, useState } from 'react'
import { playText, stopAudio } from '../lib'

interface Props {
  text: string
  voice: string
  /** 紧凑模式：只显示图标按钮，用在列表里 */
  compact?: boolean
  /** 循环档位；不传则不显示循环按钮 */
  repeatOptions?: number[]
  /** 朗读失败时回调（后端 503 或音频加载失败） */
  onError?: (message: string) => void
}

const SPEEDS: { rate: number; label: string; hint: string }[] = [
  { rate: 0, label: '常速', hint: '正常语速' },
  { rate: -25, label: '慢速', hint: '放慢 25%，适合跟读' },
  { rate: -45, label: '极慢', hint: '放慢 45%，拆音用' },
]

export default function PlayButton({
  text,
  voice,
  compact = false,
  repeatOptions = [1, 3, 5],
  onError,
}: Props) {
  const [rate, setRate] = useState(0)
  const [repeat, setRepeat] = useState(1)
  const [playing, setPlaying] = useState(false)
  const [err, setErr] = useState('')

  // 换内容时停掉上一句，避免串音
  useEffect(() => {
    stopAudio()
    setPlaying(false)
    setErr('')
  }, [text])

  useEffect(() => {
    return () => stopAudio()
  }, [])

  const play = async () => {
    if (playing) {
      stopAudio()
      setPlaying(false)
      return
    }
    setPlaying(true)
    setErr('')
    try {
      const failure = await playText(text, {
        voice,
        rate,
        repeat,
        gapMs: 600,
        onEnd: () => setPlaying(false),
      })
      if (failure) {
        setErr(failure)
        onError?.(failure)
      }
    } finally {
      setPlaying(false)
    }
  }

  const tip = err ? <div className="note" style={{ color: 'var(--bad)', marginTop: 4 }}>{err}</div> : null

  if (compact) {
    return (
      <>
        <button
          className="btn sm"
          title={err || `朗读（${playing ? '点击停止' : '点击播放'}）`}
          aria-label={err || `朗读（${playing ? '点击停止' : '点击播放'}）`}
          onClick={play}
          style={{ minWidth: 34, borderColor: err ? 'var(--bad-line)' : undefined }}
        >
          {playing ? '⏹' : '🔊'}
        </button>
        {err && (
          <span role="status" className="note" style={{ color: 'var(--bad)', marginLeft: 4 }}>
            {err}
          </span>
        )}
      </>
    )
  }

  return (
    <div>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          flexWrap: 'wrap',
          padding: '8px 10px',
          background: 'var(--line-soft)',
          borderRadius: 9,
        }}
      >
        <button
          className="btn sm"
          onClick={play}
          style={{
            minWidth: 74,
            background: playing ? 'var(--accent)' : undefined,
            borderColor: playing ? 'var(--accent)' : undefined,
            color: playing ? '#fff' : undefined,
          }}
        >
          {playing ? '⏹ 停止' : '🔊 播放'}
        </button>

        <div style={{ width: 1, height: 18, background: 'var(--line)' }} />

        {SPEEDS.map((s) => (
          <button
            key={s.rate}
            className={`chip ${rate === s.rate ? 'on' : ''}`}
            style={{ padding: '3px 9px', fontSize: 11.5 }}
            title={s.hint}
            onClick={() => setRate(s.rate)}
          >
            {s.label}
          </button>
        ))}

        {repeatOptions.length > 1 && (
          <>
            <div style={{ width: 1, height: 18, background: 'var(--line)' }} />
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>循环</span>
            {repeatOptions.map((n) => (
              <button
                key={n}
                className={`chip ${repeat === n ? 'on' : ''}`}
                style={{ padding: '3px 8px', fontSize: 11.5 }}
                onClick={() => setRepeat(n)}
              >
                {n === 1 ? '1 遍' : `${n} 遍`}
              </button>
            ))}
          </>
        )}
      </div>
      {tip}
    </div>
  )
}
