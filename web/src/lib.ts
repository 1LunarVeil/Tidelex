/** 音频播放：整句/单词朗读 + 循环 + 语速档位。
 *
 *  为什么不用 <audio> 直接绑 src：需要"循环 N 遍后自动停"和
 *  "一次只响一个"的控制，封装一层比在组件里各写一遍可靠。
 */

let currentAudio: HTMLAudioElement | null = null
let currentToken = 0

export interface PlayOptions {
  /** 循环次数；0 = 不停（手动停） */
  repeat?: number
  /** 语速百分比，负数变慢。 */
  rate?: number
  /** 音色 id */
  voice?: string
  /** 每轮之间的间隔毫秒，留给跟读 */
  gapMs?: number
  onEnd?: () => void
}

/** 停掉当前正在播放的音频。 */
export function stopAudio(): void {
  currentToken += 1
  if (currentAudio) {
    currentAudio.pause()
    currentAudio.src = ''
    currentAudio = null
  }
}

export function ttsUrl(text: string, voice?: string, rate?: number): string {
  const qs = new URLSearchParams({ text })
  if (voice) qs.set('voice', voice)
  if (rate !== undefined && rate !== 0) qs.set('rate', String(rate))
  return `/api/tts?${qs}`
}

/** 播放一段文本。返回的 Promise 在全部循环结束后 resolve。 */
export async function playText(
  text: string,
  opts: PlayOptions = {},
): Promise<string | null> {
  const clean = (text || '').trim()
  if (!clean) return null

  stopAudio()
  const token = currentToken
  const repeat = opts.repeat ?? 1
  const gap = opts.gapMs ?? 400
  const url = ttsUrl(clean, opts.voice, opts.rate)
  let failure: string | null = null

  for (let round = 0; round < Math.max(repeat, 1); round++) {
    if (token !== currentToken) return failure
    await new Promise<void>((resolve) => {
      const audio = new Audio(url)
      audio.crossOrigin = 'same-origin'
      currentAudio = audio
      const fail = () => {
        failure = '朗读失败：未检测到可用语音。请确认已安装英语语音包，或检查系统语音服务。'
        finish()
      }
      const finish = () => {
        audio.onended = null
        audio.onerror = null
        audio.onplaying = null
        if (currentAudio === audio) currentAudio = null
        resolve()
      }
      audio.onended = finish
      audio.onplaying = () => { failure = null }
      // 音频加载失败也要 resolve，否则循环会卡死
      audio.onerror = fail
      audio.play().catch(fail)
    })
    if (failure) return failure
    if (token !== currentToken) return failure
    if (round + 1 < repeat && gap > 0) {
      await new Promise((r) => setTimeout(r, gap))
    }
  }
  opts.onEnd?.()
  return failure
}

export function playAudio(url: string): Promise<void> {
  stopAudio()
  return new Promise<void>((resolve) => {
    const audio = new Audio(url)
    currentAudio = audio
    const done = () => {
      if (currentAudio === audio) currentAudio = null
      resolve()
    }
    audio.onended = done
    audio.onerror = done
    audio.play().catch(done)
  })
}

export function todayStr(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

export function fmtInterval(days: number): string {
  if (days < 1 / 24) return '几分钟后'
  if (days < 1) return `${Math.round(days * 24)} 小时后`
  if (days < 30) return `${Math.round(days)} 天后`
  if (days < 365) return `${Math.round(days / 30)} 个月后`
  return `${(days / 365).toFixed(1)} 年后`
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function pct(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return `${Math.round(v)}%`
}

export function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v))
}

/** 从释义串里剥出词性，用于拼写题展示"给词性猜词"。 */
export function posLabel(pos: string[]): string {
  if (!pos.length) return ''
  const map: Record<string, string> = {
    n: 'n.', v: 'v.', adj: 'adj.', adv: 'adv.', prep: 'prep.',
    conj: 'conj.', pron: 'pron.', art: 'art.', num: 'num.',
    int: 'int.', abbr: 'abbr.', vt: 'vt.', vi: 'vi.', phr: 'phr.',
  }
  return pos.map((p) => map[p] || p).join(' / ')
}

/** 去掉释义前的词性标记，只留中文，用于"看中文写英文"的题干。 */
export function stripPos(trans: string): string {
  return trans.replace(/^((?:[a-z]{1,4}\.?(?:&[a-z]{1,4}\.?)?[\s,、]*)+)/i, '').trim()
}

export function fileStamp(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`
}

export function downloadBlob(content: string, filename: string, type = 'application/json') {
  const blob = new Blob([content], { type })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
