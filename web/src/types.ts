/** 类型定义：与后端 API 的响应结构一一对应。 */

export type Mode = 'recognize' | 'spell' | 'recall' | 'dictation'
export type QueueMode = 'mixed' | 'review' | 'mistakes'
export type FocusMode = 'mixed' | 'review' | 'mistakes' | 'sentences' | 'dictation'

export interface Word {
  id: number
  headword: string
  trans: string[]
  pos: string[]
  ipa_uk: string | null
  ipa_us: string | null
  exchange: string | null
  freq_rank: number | null
  def_en?: string | null
  card_id: number | null
  due: string | null
  stability: number | null
  reps: number | null
  wrong_n: number
}

export interface QueueItem {
  card_id: number
  word_id: number
  mode: Mode
  headword: string
  trans: string[]
  pos: string[]
  ipa_uk: string | null
  ipa_us: string | null
  is_new: boolean
  stability: number | null
}

export interface Queue {
  wordbook_id: string
  mode?: QueueMode
  count: number
  items: QueueItem[]
}

interface Band {
  key: string
  label: string
  count: number
}

interface Projection {
  remaining: number
  new_per_day: number
  days_to_first_pass: number | null
  days_until_exam: number | null
  fits: boolean | null
  paused?: boolean
}

export interface Today {
  wordbook_id: string
  total: number
  learned: number
  unseen: number
  due: number
  bands: Band[]
  today: { reviews: number; wrong: number; minutes?: number }
  streak: number
  progress: number
  new_per_day: number
  review_per_day: number
  today_new?: number
  today_review?: number
  new_used?: number
  review_used?: number
  pause_new?: boolean
  projection: Projection
  wordbook_exists?: boolean
}

export interface AnswerResult {
  card_id: number
  review_id: number
  state: number
  stability: number | null
  difficulty: number | null
  due: string
  interval_days: number
  verdict: string
  correct: boolean
  rating: number
  expected: string
  detail: {
    hint?: string
    distance?: number
    matched_form?: string
    coverage?: number
    hit?: string[]
    missed?: string[]
  }
}

export interface Wordbook {
  id: string
  name: string
  description: string
  kind: string
  word_count: number
  real_count: number
  source: string
  created_at: string
}

export interface BuiltinWordbook {
  id: string
  name: string
  description: string
  count: number
  imported: boolean
  source?: string
  online_available?: boolean
}

export interface BuildStatus {
  running: boolean
  progress: number
  message: string
  status: 'idle' | 'running' | 'done' | 'failed' | 'cancelled'
  error: string
  books: { id: string; name: string; total: number }[]
  ecdict_ready?: boolean
  local_refs?: string[]
}

export interface VoicePreset {
  id: string
  label: string
  accent: string
}

export interface OnlineWordbook {
  id: string
  local_id?: string
  name: string
  description: string
  category: string
  words: number
  size: number
  installed: boolean
  source: string
  license: string
  source_url: string
}

export interface OnlineCatalog {
  items: OnlineWordbook[]
  source: string
  license: string
  source_url: string
  commit: string
}

export interface TTSStatus {
  sapi_installed?: boolean
  english_voice?: string | null
  voices?: { name: string; culture: string; gender: string }[]
  edge_available?: boolean
  edge_label?: string
  offline_ready?: boolean
}

interface DailyPoint {
  date: string
  reviews: number
  wrong: number
  cards: number
  accuracy: number | null
}

interface ModeStat {
  mode: string
  label: string
  count: number
  accuracy: number
  avg_seconds: number
}

interface HardWord {
  id: number
  headword: string
  trans: string[]
  attempts: number
  lapses: number
  stability: number | null
}

interface ExamTypeStat {
  qtype: string
  sessions: number
  total: number
  correct: number
  accuracy: number
}

interface ExamRecord {
  id: number
  exam_date: string
  paper: string
  qtype: string
  total: number
  correct: number
  accuracy: number
  causes: string
  note: string
}

export interface Diagnosis {
  wordbook_id: string
  period: string
  total_reviews: number
  avg_accuracy: number | null
  bottleneck: string
  advice: string[]
  hardest_words: string[]
  streak: number
  mode_breakdown: ModeStat[]
  note: string
  engine: string
}

export interface Stats {
  overview: Today
  daily: DailyPoint[]
  modes: ModeStat[]
  hardest: HardWord[]
  error_tags: { tag: string; count: number; sessions?: number; share?: number; wrong_questions?: number; wrong_share?: number }[]
  exams: { by_type: ExamTypeStat[]; sessions: number; recent: ExamRecord[] }
  translation: {
    total: number
    avg_score: number | null
    avg_score_ai: number | null
    avg_score_rule: number | null
    ai_count: number
    rule_count: number
    last_at: string
  }
  projection: Projection
  diagnosis: Diagnosis
}

interface TranslationError {
  excerpt: string
  issue: string
  suggestion: string
  type: string
}

export interface TranslationGrade {
  score: number
  dimensions: Record<string, number>
  errors: TranslationError[]
  reference: string
  summary: string
  missed_terms?: string[]
  source: string
  answer: string
  engine: 'ai' | 'rule'
  model?: string
  degraded?: boolean
  cached?: boolean
}

export interface Provider {
  name: string
  label: string
  kind: 'local' | 'cloud' | string
  base_url: string
  model: string
  timeout: number
  enabled: number
  max_tokens: number
  connect_timeout: number
  read_timeout: number
  price: Record<string, { input?: number; output?: number } | number>
  consent_at: string
  has_key: boolean
  key_masked: string
  key_state?: string
}

export interface ProviderHealth {
  name: string
  label: string
  base_url: string
  kind?: string
  model: string
  ok: boolean
  detail: string
  elapsed_ms: number
  enabled: number
  error_kind?: string
}

export interface BudgetState {
  date: string
  tokens: number
  cost: number
  calls: number
  ok: number
  failed: number
  total_seconds: number
  token_limit: number
  cost_limit: number
  currency: string
  reserved_tokens: number
  exceeded: boolean
  reason: string
}

export interface ActiveRole {
  provider: string
  label: string
  kind: string
  model: string
}

interface RoleDef {
  key: string
  label: string
  desc: string
}

interface ProviderTemplate {
  id: string
  label: string
  kind: string
  base_url: string
  hint: string
}

export interface ProvidersResponse {
  items: Provider[]
  roles: Record<string, string>
  role_models: Record<string, string>
  active: Record<string, ActiveRole>
  today: {
    date: string
    calls: number
    ok: number
    failed: number
    total_seconds: number
    tokens?: number
    cost?: number
  }
  budget: BudgetState
  templates: ProviderTemplate[]
  role_defs: RoleDef[]
}

export interface AiLog {
  id: number
  role: string
  provider: string
  model: string
  ok: number
  elapsed_ms: number
  fallback: string
  error: string
  created_at: string
  prompt_tokens?: number
  out_tokens?: number
  estimated?: number
  est_cost?: number
}

export interface WordDetailAI {
  core_sense: string
  collocations: string[]
  example: string
  example_zh: string
  confusable: { word: string; diff: string }[]
  mnemonic: string
  engine: string
  model?: string
  cached?: boolean
  degraded?: boolean
  word_id?: number
  headword?: string
  local?: {
    core_sense: string
    all_senses: string[]
    ipa_uk: string | null
    ipa_us: string | null
    def_en: string
    forms: { tag: string; form: string }[]
    freq_rank: number | null
  }
}

export type Settings = Record<string, string>

export interface Sentence {
  id?: number
  en: string
  zh?: string | null
  source?: string
  level?: string
  notes?: string | null
  word_count?: number
  practice_count?: number
  best_score?: number | null
  last_practiced?: string | null
  zh_engine?: string
  favorite?: number
  vocab_hits?: string[]
  vocab_hit_count?: number
  local_hint?: string
}

export interface SentenceStats {
  total: number
  untranslated: number
  practiced: number
  avg_best: number | null
  by_level: Record<string, number>
  sources: { source: string; count: number; untranslated: number }[]
}

export interface ChatMessage {
  id?: number
  role: 'user' | 'assistant' | 'ai'
  content?: string
  text?: string
  engine?: string
  model?: string
  created_at?: string
  needs_consent?: boolean
}

interface PlanTask {
  key: string
  label: string
  count: number
  unit: string
  estimate_min: number
}

export interface DailyPlan {
  date: string
  wordbook_id: string
  available_minutes: number
  focus: FocusMode
  focus_label: string
  pause_new: boolean
  new_per_day: number
  review_per_day: number
  tasks: PlanTask[]
  total_minutes: number
  due: number
  unseen: number
  streak: number
  accuracy: number | null
  reason: string
  plan_new?: number
  plan_review?: number
  due_review_budget?: number
  mistakes_budget?: number
  mistake_count?: number
  mistake_done_today?: number
  review_label?: string
  new_used?: number
  review_used?: number
  source?: string
  mistakes?: { wrong_words: number; weak_words: number; low_sentences: number; top: { word_id: number; headword: string; lapses: number }[] }
  adjustments_today?: number
  max_adjust_per_day?: number
}

interface PlanChange {
  key: string
  label: string
  before: string | number
  after: string | number
}

export interface Adjustment {
  id: number
  date: string
  reason: string
  engine: string
  status: 'pending' | 'applied' | 'rejected' | 'rolled_back'
  created_at: string
  decided_at?: string
  rolled_back_at?: string
  changes: PlanChange[]
  before?: Record<string, unknown>
  after?: Record<string, unknown>
  feedback_id?: number
  model?: string
  need_adjust?: boolean
  max_per_day?: number
  used_today?: number
}

interface MistakeWord {
  word_id: number
  headword: string
  trans: string[]
  ipa: string | null
  exchange: string | null
  lapses: number
  reps: number
  wrong_times: number
  stability: number | null
  difficulty: number | null
  last_wrong_answer: string
  last_wrong_mode: string
}

export interface MistakeSummary {
  wordbook_id: string
  words: MistakeWord[]
  weak: { word_id: number; headword: string; trans: string[]; stability: number | null; lapses: number; reps: number }[]
  sentences: { id: number; en: string; zh: string | null; source: string; level: string; practice_count: number; best_score: number | null; last_practiced: string | null }[]
  missed_senses: { word_id: number | null; headword?: string; answer: string; verdict: string; at: string }[]
  counts: { words: number; weak: number; sentences: number; missed_senses: number }
}

export interface SystemStatus {
  version: string
  frozen: boolean
  data_dir: string
  wordbooks: number
  active_wordbook: string
  active_exists: boolean
  tts: TTSStatus
  key_store?: string
  key_store_secure?: boolean
  ai: {
    active: Record<string, ActiveRole>
    budget: BudgetState
    has_cloud: boolean
    cloud_share_consent: boolean
  }
  build: BuildStatus
}
