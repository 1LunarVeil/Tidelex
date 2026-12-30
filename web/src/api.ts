/** 所有后端调用集中在这里，组件不直接写 fetch。
 *  统一错误处理：非 2xx 抛出带后端 detail 的 Error，界面可直接显示。 */

import type {
  Adjustment,
  AiLog,
  AnswerResult,
  BudgetState,
  BuildStatus,
  BuiltinWordbook,
  ChatMessage,
  OnlineCatalog,
  DailyPlan,
  Diagnosis,
  FocusMode,
  Mode,
  MistakeSummary,
  ProviderHealth,
  ProvidersResponse,
  Queue,
  QueueMode,
  Sentence,
  Settings,
  Stats,
  SystemStatus,
  Today,
  TranslationGrade,
  TTSStatus,
  VoicePreset,
  Word,
  Wordbook,
  WordDetailAI,
} from './types'

const BASE = '/api'

/** 同源 cookie（HttpOnly）由浏览器自动携带；fetch 显式声明 credentials 兼容桌面壳。 */
const CRED: RequestCredentials = 'same-origin'

function withCred(init?: RequestInit): RequestInit {
  return { credentials: CRED, ...init }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, withCred({
    headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
    ...init,
  }))
  if (!res.ok) {
    let detail = `请求失败（${res.status}）`
    try {
      const data = await res.json()
      if (typeof data.detail === 'string') detail = data.detail
      else if (Array.isArray(data.detail)) {
        const first = data.detail[0]
        if (first?.msg) {
          const loc = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : ''
          const msg = String(first.msg)
          const zh = /greater than or equal/i.test(msg) ? '数值低于允许下限'
            : /less than or equal/i.test(msg) ? '数值超过允许上限'
            : /string should have at least/i.test(msg) ? '内容过短'
            : /string should have at most/i.test(msg) ? '内容过长'
            : /field required/i.test(msg) ? '缺少必填项'
            : /not a valid/i.test(msg) ? '格式不正确'
            : /should be a valid/i.test(msg) ? '格式不正确'
            : /extra inputs/i.test(msg) ? '包含未识别字段'
            : msg
          detail = `输入不合法${loc ? `（${loc}）` : ''}：${zh}`
        }
      }
    } catch {
      /* 响应不是 JSON，用默认文案 */
    }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

export const api = {
  // 学习
  today: (wordbookId?: string) =>
    request<Today>(`/today${wordbookId ? `?wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`),

  queue: (wordbookId?: string, mode: QueueMode = 'mixed', limit = 0, focus = '') => {
    const qs = new URLSearchParams({ mode })
    if (wordbookId) qs.set('wordbook_id', wordbookId)
    if (limit > 0) qs.set('limit', String(limit))
    if (focus) qs.set('focus', focus)
    return request<Queue>(`/queue?${qs}`)
  },

  answer: (body: {
    wordbook_id: string
    word_id: number
    mode: Mode
    answer: string
    elapsed_ms: number
    self_rating?: number
    client_token?: string
  }) =>
    request<AnswerResult>('/answer', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // 词库
  wordbooks: () =>
    request<{ items: Wordbook[]; voices: VoicePreset[]; empty: boolean }>('/wordbooks'),

  builtinWordbooks: () =>
    request<{ items: BuiltinWordbook[]; hint?: string }>('/wordbooks/builtin'),

  loadBuiltin: (only?: string, reloadAll = false) =>
    request<{ loaded: { id: string; total?: number; error?: string }[] }>(
      `/wordbooks/builtin/load?only=${encodeURIComponent(only || '')}&reload_all=${reloadAll}`,
      { method: 'POST' },
    ),

  onlineWordbooks: () => request<OnlineCatalog>('/wordbooks/online'),
  downloadOnlineWordbook: (itemId: string) =>
    request<{
      id: string; catalog_id: string; name: string; inserted: number; updated: number
      total: number; source: string; license: string
    }>(
      `/wordbooks/online/${encodeURIComponent(itemId)}/download`,
      { method: 'POST' },
    ),

  buildStatus: () => request<BuildStatus>('/wordbooks/build/status'),
  buildStart: () => request<BuildStatus>('/wordbooks/build/start', { method: 'POST' }),
  buildCancel: () => request<BuildStatus>('/wordbooks/build/cancel', { method: 'POST' }),

  words: (params: {
    q?: string
    wordbook_id?: string
    state?: string
    limit?: number
    offset?: number
  }) => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.wordbook_id) qs.set('wordbook_id', params.wordbook_id)
    if (params.state) qs.set('state', params.state)
    qs.set('limit', String(params.limit ?? 120))
    qs.set('offset', String(params.offset ?? 0))
    return request<{ total: number; items: Word[] }>(`/words?${qs}`)
  },

  word: (id: number, wordbookId?: string) =>
    request<Word & { related: { headword: string }[] }>(
      `/words/${id}${wordbookId ? `?wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`,
    ),

  importText: (body: {
    id: string
    name: string
    description?: string
    entries: { headword: string; trans: string[] }[]
  }) =>
    request<{ id: string; inserted: number; total: number }>('/wordbooks', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  uploadWordbook: async (file: File, name: string) => {
    const form = new FormData()
    form.append('file', file)
    const res = await fetch(
      `${BASE}/wordbooks/upload?name=${encodeURIComponent(name)}`,
      withCred({ method: 'POST', body: form }),
    )
    if (!res.ok) {
      const data = await res.json().catch(() => ({}))
      throw new ApiError(res.status, data.detail || '上传失败')
    }
    return (await res.json()) as { id: string; inserted: number; total: number }
  },

  deleteWordbook: (id: string) =>
    request<{ ok: boolean; deleted?: string; active_wordbook?: string }>(
      `/wordbooks/${encodeURIComponent(id)}`,
      { method: 'DELETE' },
    ),

  // 朗读
  voices: (force = false) =>
    request<{ presets: VoicePreset[]; sapi: string[]; status: TTSStatus }>(
      `/tts/voices${force ? '?force=true' : ''}`,
    ),

  // 翻译与 AI
  gradeTranslation: (body: {
    source: string
    answer: string
    direction: 'en2zh' | 'zh2en'
    reference?: string
    persist?: boolean
  }) =>
    request<TranslationGrade>('/translate/grade', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  explainSentence: (sentence: string, translation?: string) =>
    request<{ text: string; engine: string; model: string; degraded?: boolean }>('/ai/explain', {
      method: 'POST',
      body: JSON.stringify({ sentence, translation }),
    }),

  wordCard: (wordId: number, force = false, wordbookId?: string) =>
    request<WordDetailAI>('/ai/word-card', {
      method: 'POST',
      body: JSON.stringify({ word_id: wordId, force, wordbook_id: wordbookId }),
    }),

  hint: (body: {
    word: string
    trans: string[]
    pos: string[]
    mode: string
    attempt?: string
    hints_used?: number
  }) =>
    request<{ hint: string; reveal_first?: string; engine: string; model?: string }>('/ai/hint', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  quiz: (body: {
    word: string
    trans: string[]
    pos: string[]
    example?: string
    exchange?: string
  }) =>
    request<{
      items: { kind: string; stem: string; answer: string; explanation: string }[]
      engine: string
      model?: string
    }>('/ai/quiz', { method: 'POST', body: JSON.stringify(body) }),

  chat: (question: string, context?: Record<string, unknown>, consentToken = '') =>
    request<{
      text: string; engine: string; model: string; degraded?: boolean
      needs_consent?: boolean; consent_token?: string
    }>(
      '/ai/chat',
      {
        method: 'POST',
        body: JSON.stringify({ question, context, consent_token: consentToken }),
      },
    ),

  chatHistory: (limit = 60) =>
    request<{ items: ChatMessage[] }>(`/ai/chat/history?limit=${limit}`),

  clearChat: () => request<{ ok: boolean }>('/ai/chat/history', { method: 'DELETE' }),

  // Provider
  providers: () => request<ProvidersResponse>('/providers'),

  saveProvider: (body: {
    name: string
    label: string
    kind: string
    base_url: string
    api_key?: string | null
    model: string
    timeout: number
    enabled: number
    max_tokens: number
    connect_timeout: number
    read_timeout: number
    price_json: string
  }) => request<{ ok: boolean; key_cleared?: boolean }>('/providers', { method: 'POST', body: JSON.stringify(body) }),

  deleteProvider: (name: string) =>
    request<{ ok: boolean }>(`/providers/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  providerModels: (name: string) =>
    request<{ name: string; base_url: string; selected: string; models: string[] }>(
      `/providers/${encodeURIComponent(name)}/models`,
    ),

  switchModel: (name: string, model: string) =>
    request<{ ok: boolean; name: string; model: string; max_tokens: number }>(
      `/providers/${encodeURIComponent(name)}/model`,
      { method: 'POST', body: JSON.stringify({ model }) },
    ),

  testProviders: () => request<{ items: ProviderHealth[] }>('/providers/test', { method: 'POST' }),

  setRole: (role: string, provider: string, model?: string) =>
    request<{ ok: boolean }>('/providers/role', {
      method: 'POST',
      body: JSON.stringify({ role, provider, model }),
    }),

  setRolesBatch: (provider: string, roles: string[] = []) =>
    request<{ ok: boolean; roles: string[]; provider: string }>('/providers/roles/batch', {
      method: 'POST',
      body: JSON.stringify({ provider, roles }),
    }),

  aiLogs: (limit = 30) => request<{ items: AiLog[] }>(`/ai/logs?limit=${limit}`),
  clearAiLogs: () => request<{ ok: boolean; deleted: number }>('/ai/logs', { method: 'DELETE' }),
  budget: () => request<BudgetState>('/ai/budget'),

  // 学习计划 / 反馈
  planToday: () => request<DailyPlan>('/plan/today'),
  savePlan: (body: {
    new_per_day: number
    review_per_day: number
    daily_minutes: number
    focus: FocusMode
    pause_new: boolean
  }) => request<DailyPlan>('/plan/settings', { method: 'PUT', body: JSON.stringify(body) }),
  submitFeedback: (body: {
    content?: string
    mood?: number | null
    available_minutes?: number | null
    source?: string
    tags?: string[]
    use_ai?: boolean
  }) =>
    request<Adjustment>('/plan/feedback', { method: 'POST', body: JSON.stringify(body) }),

  adjustments: () =>
    request<{ items: Adjustment[]; used_today: number; max_per_day: number }>('/plan/adjustments'),

  confirmAdjustment: (id: number) =>
    request<{ ok: boolean; id: number; status: string }>(`/plan/adjustments/${id}/confirm`, { method: 'POST' }),

  rejectAdjustment: (id: number) =>
    request<{ ok: boolean; id: number; status: string }>(`/plan/adjustments/${id}/reject`, { method: 'POST' }),

  rollbackAdjustment: (id: number) =>
    request<{ ok: boolean; id: number; status: string }>(`/plan/adjustments/${id}/rollback`, { method: 'POST' }),

  // 错题本
  mistakes: (wordbookId?: string) =>
    request<MistakeSummary>(`/mistakes${wordbookId ? `?wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`),

  // 真题
  addExam: (body: {
    qtype: string
    total: number
    correct: number
    causes: string[]
    note: string
    paper: string
    exam_date?: string
  }) => request<{ ok: boolean }>('/exams', { method: 'POST', body: JSON.stringify(body) }),
  deleteExam: (id: number) => request<{ ok: boolean }>(`/exams/${id}`, { method: 'DELETE' }),

  // 统计
  stats: (wordbookId?: string, days = 14) =>
    request<Stats>(
      `/stats?days=${days}${wordbookId ? `&wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`,
    ),

  report: (withAi = false, wordbookId?: string) =>
    request<{
      data: Record<string, unknown>
      markdown: string
      ai: string | null
      diagnosis: Diagnosis
      diagnosis_markdown: string
    }>(`/report?with_ai=${withAi}${wordbookId ? `&wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`),

  exportReport: (wordbookId?: string) =>
    request<{ markdown: string; filename: string }>(
      `/report/export${wordbookId ? `?wordbook_id=${encodeURIComponent(wordbookId)}` : ''}`,
    ),

  // 句子库
  sentenceStats: () =>
    request<{
      total: number
      untranslated: number
      practiced: number
      avg_best: number | null
      by_level: Record<string, number>
      sources: { source: string; count: number; untranslated: number }[]
    }>('/sentences/stats'),

  sentences: (params: {
    source?: string
    level?: string
    state?: string
    order?: string
    limit?: number
    offset?: number
    with_vocab?: boolean
  }) => {
    const qs = new URLSearchParams()
    if (params.source) qs.set('source', params.source)
    if (params.level) qs.set('level', params.level)
    if (params.state) qs.set('state', params.state)
    if (params.order) qs.set('order', params.order)
    if (params.with_vocab) qs.set('with_vocab', 'true')
    qs.set('limit', String(params.limit ?? 50))
    qs.set('offset', String(params.offset ?? 0))
    return request<{ total: number; items: Sentence[] }>(`/sentences?${qs}`)
  },

  sentence: (id: number) => request<Sentence>(`/sentences/${id}`),

  patchSentence: (id: number, body: { favorite?: boolean; zh?: string; notes?: string }) =>
    request<Sentence>(`/sentences/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),

  deleteSentence: (id: number) =>
    request<{ ok: boolean }>(`/sentences/${id}`, { method: 'DELETE' }),

  importSentences: (body: {
    text?: string
    items?: { en: string; zh?: string }[]
    source?: string
    min_words?: number
    auto_split?: boolean
  }) =>
    request<{ inserted: number; updated: number; skipped: number; checked: number }>(
      '/sentences/import',
      { method: 'POST', body: JSON.stringify(body) },
    ),

  importSampleSentences: () =>
    request<{ inserted: number; updated: number; skipped: number; checked: number }>(
      '/sentences/samples',
      { method: 'POST' },
    ),

  pickSentences: (n = 5, level = '', source = '', favorite = false) =>
    request<{ items: Sentence[] }>(
      `/sentences/practice/pick?n=${n}&level=${encodeURIComponent(level)}&source=${encodeURIComponent(source)}${favorite ? '&favorite=true' : ''}`,
    ),

  gradeSentence: (body: { sentence_id: number; direction: string; answer: string }) =>
    request<
      TranslationGrade & {
        history: { score: number; at: string }[]
        practice_count?: number
        sentence: Sentence
      }
    >('/sentences/practice/grade', { method: 'POST', body: JSON.stringify(body) }),

  prefillTranslations: (limit = 20, overwrite = false) =>
    request<{ done: number; failed: number; message: string; errors?: string[] }>(
      '/sentences/prefill',
      { method: 'POST', body: JSON.stringify({ limit, overwrite }) },
    ),

  // 设置
  settings: () => request<Settings>('/settings'),

  saveSettings: (values: Record<string, string>) =>
    request<Settings>('/settings', { method: 'POST', body: JSON.stringify({ values }) }),

  // 备份
  backup: () => request<Record<string, unknown>>('/backup'),

  restore: (payload: Record<string, unknown>) =>
    request<{ restored: Record<string, number>; from_version?: number; schema_version?: number }>(
      '/backup/restore',
      { method: 'POST', body: JSON.stringify(payload) },
    ),

  // 系统
  systemStatus: () => request<SystemStatus>('/system/status'),
}
