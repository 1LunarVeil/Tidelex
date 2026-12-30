import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type {
  ActiveRole,
  AiLog,
  BudgetState,
  Provider,
  ProviderHealth,
  ProvidersResponse,
  Settings,
  SystemStatus,
  TTSStatus,
  VoicePreset,
} from '../types'
import { COPY } from '../copy'

interface Props {
  onSettingsSaved: (s: Settings) => void
  onOpenHelp: () => void
}

const ROLE_FALLBACK = [
  { key: 'grade', label: '批改', desc: '翻译与造句批改' },
  { key: 'explain', label: '讲解', desc: '单词精讲、长难句结构、提示与出题' },
  { key: 'report', label: '周报与诊断', desc: '学习诊断与计划建议' },
  { key: 'chat', label: '对话助教', desc: '学习问答与计划讨论' },
  { key: 'translate_batch', label: '批量翻译', desc: '为句子库补参考译文' },
]

interface Draft {
  name: string
  label: string
  kind: 'local' | 'cloud'
  base_url: string
  api_key: string
  model: string
  timeout: number
  enabled: number
  max_tokens: number
  connect_timeout: number
  read_timeout: number
  price_json: string
  isNew: boolean
}

function emptyDraft(kind: 'local' | 'cloud'): Draft {
  return {
    name: kind === 'cloud' ? `cloud-${Date.now()}` : `local-${Date.now()}`,
    label: kind === 'cloud' ? '云端 / 网关' : '本地端点',
    kind,
    base_url: kind === 'cloud' ? 'https://your-gateway.example.com/v1' : 'http://127.0.0.1:1234/v1',
    api_key: '',
    model: '',
    timeout: 180,
    enabled: 1,
    max_tokens: 0,
    connect_timeout: 10,
    read_timeout: 180,
    price_json: '{}',
    isNew: true,
  }
}

const ERROR_LABEL: Record<string, string> = {
  dns: 'DNS 解析失败',
  tls: '证书错误',
  auth: '401 鉴权失败',
  forbidden: '403 无权限',
  rate_limit: '429 限流',
  not_found: '模型或接口不存在',
  timeout: '超时',
  refused: '连接被拒绝',
  empty: '响应为空',
  no_model: '未选择模型',
  unknown: '连接失败',
}

export default function SettingsPage({ onSettingsSaved, onOpenHelp }: Props) {
  const [settings, setSettings] = useState<Settings>({})
  const [providers, setProviders] = useState<ProvidersResponse | null>(null)
  const [health, setHealth] = useState<ProviderHealth[]>([])
  const [logs, setLogs] = useState<AiLog[]>([])
  const [sys, setSys] = useState<SystemStatus | null>(null)
  const [voices, setVoices] = useState<VoicePreset[]>([])
  const [ttsStatus, setTtsStatus] = useState<TTSStatus | null>(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [modelLists, setModelLists] = useState<Record<string, string[]>>({})
  const [showLogs, setShowLogs] = useState(false)
  const [budget, setBudget] = useState<BudgetState | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const savedCaRef = useRef('')
  const savedRoleModelsRef = useRef<Record<string, string>>({})

  const load = useCallback(async () => {
    // 各接口独立加载：某个接口失败（如 TTS 状态枚举慢/失败）不拖垮整个设置页
    const [s, p, v, st, lg, bg] = await Promise.allSettled([
      api.settings(), api.providers(), api.voices(), api.systemStatus(),
      api.aiLogs(40), api.budget(),
    ])
    const errs: string[] = []
    if (s.status === 'fulfilled') {
      setSettings(s.value)
      savedCaRef.current = s.value.custom_ca_file || ''
    } else errs.push('设置')
    if (p.status === 'fulfilled') {
      setProviders(p.value)
      savedRoleModelsRef.current = { ...(p.value.role_models || {}) }
    } else errs.push('AI 端点')
    if (v.status === 'fulfilled') {
      setVoices(v.value.presets)
      setTtsStatus(v.value.status)
    } else errs.push('朗读状态')
    if (st.status === 'fulfilled') setSys(st.value)
    if (lg.status === 'fulfilled') setLogs(lg.value.items)
    if (bg.status === 'fulfilled') setBudget(bg.value)
    if (errs.length) setErr(`${errs.join('、')}加载失败，其余设置仍可修改`)
  }, [])

  useEffect(() => {
    load().catch((e) => setErr(e.message))
  }, [load])

  const flash = (text: string) => {
    setMsg(text)
    setErr('')
    setTimeout(() => setMsg(''), 3000)
  }

  const saveNumber = (key: string, raw: string, lo: number, hi: number, label: string) => {
    const text = String(raw ?? '').trim()
    const num = Number(text)
    if (!text || !Number.isFinite(num) || num < lo || num > hi) {
      setErr(`${label}应在 ${lo}–${hi} 之间`)
      load()
      return
    }
    save({ [key]: String(Math.round(num)) })
  }

  const save = async (patch: Record<string, string>) => {
    setBusy(true)
    setErr('')
    try {
      const next = await api.saveSettings(patch)
      setSettings(next)
      if ('custom_ca_file' in patch) savedCaRef.current = next.custom_ca_file || ''
      onSettingsSaved(next)
      flash('已保存')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const loadModels = async (name: string) => {
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const r = await api.providerModels(name)
      setModelLists((prev) => ({ ...prev, [name]: r.models }))
      if (r.models.length === 0) {
        setErr('端点没有返回模型列表。请确认服务已启动并加载了模型，也可以在编辑里手动填写模型名。')
      } else {
        flash(`读到 ${r.models.length} 个模型`)
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : '读取失败（可手动填写模型名）')
    } finally {
      setBusy(false)
    }
  }

  const switchModel = async (name: string, model: string) => {
    setBusy(true)
    setErr('')
    try {
      await api.switchModel(name, model)
      await load()
      flash(`已切换到 ${model || '（未选择）'}`)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '切换失败')
    } finally {
      setBusy(false)
    }
  }

  const testAll = async () => {
    setBusy(true)
    setMsg('')
    setErr('')
    try {
      const r = await api.testProviders()
      setHealth(r.items)
      const ok = r.items.filter((x) => x.ok).length
      flash(`${ok} / ${r.items.length} 个端点可用`)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '测试失败')
    } finally {
      setBusy(false)
    }
  }

  const saveDraft = async () => {
    if (!draft) return
    setBusy(true)
    setErr('')
    try {
      const body: Parameters<typeof api.saveProvider>[0] = {
        name: draft.name.trim(),
        label: draft.label.trim() || draft.name.trim(),
        kind: draft.kind,
        base_url: draft.base_url.trim(),
        model: draft.model.trim(),
        timeout: draft.timeout,
        enabled: draft.enabled,
        max_tokens: draft.max_tokens,
        connect_timeout: draft.connect_timeout,
        read_timeout: draft.read_timeout,
        price_json: draft.price_json || '{}',
      }
      // 新建或输入了新 Key 才发送 api_key；编辑留空表示保留原密文
      if (draft.isNew || draft.api_key) {
        body.api_key = draft.api_key
      }
      const res = await api.saveProvider(body)
      setDraft(null)
      await load()
      if (res.key_cleared) {
        flash('端点已保存；Base URL/类型已变更，原 API Key 已清空，请重新填写 Key')
      } else {
        flash('端点已保存')
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const deleteProvider = async (p: Provider) => {
    if (busy) return
    if (!confirm(`删除端点「${p.label || p.name}」？`)) return
    setBusy(true)
    setErr('')
    try {
      await api.deleteProvider(p.name)
      await load()
      flash('端点已删除')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '删除失败')
    } finally {
      setBusy(false)
    }
  }

  const assignAll = async (provider: string) => {
    setBusy(true)
    setErr('')
    try {
      await api.setRolesBatch(provider)
      await load()
      flash('已把所有角色分配给该端点')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '分配失败')
    } finally {
      setBusy(false)
    }
  }

  const exportBackup = async () => {
    try {
      const data = await api.backup()
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = `tidelex-backup-${new Date().toISOString().slice(0, 10)}.json`
      a.click()
      flash('备份已导出（不含任何 API Key）')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '导出失败')
    }
  }

  const importBackup = async (file: File) => {
    if (!confirm('恢复备份会覆盖当前所有学习记录，确定继续？')) return
    setBusy(true)
    try {
      const text = await file.text()
      const payload = JSON.parse(text)
      const r = await api.restore(payload)
      flash(`已恢复：词条 ${r.restored.words ?? 0}、卡片 ${r.restored.cards ?? 0}、句子 ${r.restored.sentences ?? 0}`)
      await load()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '恢复失败')
    } finally {
      setBusy(false)
    }
  }

  const openEdit = (p: Provider) => {
    setDraft({
      name: p.name, label: p.label, kind: (p.kind === 'cloud' ? 'cloud' : 'local'),
      base_url: p.base_url, api_key: '', model: p.model, timeout: p.timeout,
      enabled: p.enabled, max_tokens: p.max_tokens, connect_timeout: p.connect_timeout,
      read_timeout: p.read_timeout, price_json: JSON.stringify(p.price || {}),
      isNew: false,
    })
    setModelLists((prev) => ({ ...prev, [p.name]: prev[p.name] || (p.model ? [p.model] : []) }))
  }

  const applyTemplate = (base_url: string, label: string) => {
    setDraft({ ...emptyDraft('cloud'), label, base_url })
  }

  const rolesForProvider = (name: string): { key: string; label: string; active: ActiveRole }[] => {
    if (!providers) return []
    const out: { key: string; label: string; active: ActiveRole }[] = []
    for (const r of ROLE_FALLBACK) {
      const active = providers.active?.[r.key]
      if (active && active.provider === name) out.push({ key: r.key, label: r.label, active })
    }
    return out
  }

  const localProviders = providers?.items.filter((p) => p.kind !== 'cloud') || []
  const cloudProviders = providers?.items.filter((p) => p.kind === 'cloud') || []
  const roleDefs = providers?.role_defs?.length ? providers.role_defs : ROLE_FALLBACK

  const renderProvider = (p: Provider) => {
    const h = health.find((x) => x.name === p.name)
    const models = modelLists[p.name] || []
    const roles = rolesForProvider(p.name)
    return (
      <div key={p.name} style={{ borderBottom: '1px solid var(--line-soft)', padding: '12px 13px' }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontWeight: 550, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {p.label || p.name}
              <span className="tag grey">{p.kind === 'cloud' ? '云端/网关' : '本地'}</span>
              {p.has_key && <span className="tag" title={p.key_masked}>已存 Key</span>}
              {p.key_state === 'unreadable' && <span className="tag red" title="密钥无法解密，请重新填写">Key 需重填</span>}
              {h && (
                <span className={`tag ${h.ok ? '' : 'red'}`}>
                  {h.ok ? `在线 ${h.elapsed_ms}ms` : `离线 · ${ERROR_LABEL[h.error_kind || 'unknown'] || '失败'}`}
                </span>
              )}
              {!p.model && <span className="tag grey">未选模型</span>}
              {p.enabled === 0 && <span className="tag grey">已停用</span>}
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--muted)', marginTop: 3, fontFamily: 'monospace' }}>
              {p.base_url}
            </div>
            {roles.length > 0 && (
              <div style={{ fontSize: 11.5, color: 'var(--muted)', marginTop: 4 }}>
                当前角色：{roles.map((r) => `${r.label}（${r.active.model || '—'}）`).join('、')}
              </div>
            )}
            {h && !h.ok && h.detail && (
              <div style={{ fontSize: 11.5, color: 'var(--bad)', marginTop: 4 }}>{h.detail.slice(0, 180)}</div>
            )}
          </div>
          <div className="row" style={{ flex: 'none', gap: 5, flexWrap: 'wrap' }}>
            <button className="btn sm" disabled={busy} onClick={() => loadModels(p.name)}>
              {COPY.actions.readModels}
            </button>
            <button className="btn sm" onClick={() => openEdit(p)}>编辑</button>
            <button className="btn sm" disabled={busy} onClick={() => assignAll(p.name)}>一键分配</button>
            <button className="btn sm ghost" disabled={busy} onClick={() => deleteProvider(p)}>删除</button>
          </div>
        </div>

        <div style={{ marginTop: 8, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: 12, color: 'var(--muted)', flex: 'none' }}>使用的模型</span>
          {models.length > 0 ? (
            <select
              value={p.model || ''}
              onChange={(e) => switchModel(p.name, e.target.value)}
              disabled={busy}
              style={{ flex: 1, minWidth: 200 }}
            >
              <option value="">（未选择）</option>
              {models.map((m) => <option key={m} value={m}>{m}</option>)}
              {p.model && !models.includes(p.model) && <option value={p.model}>{p.model}（当前）</option>}
            </select>
          ) : (
            <span style={{ flex: 1, fontSize: 12.5, fontFamily: 'monospace' }}>
              {p.model || <span style={{ color: 'var(--muted)' }}>点「读取模型」选择，或编辑里手动填写</span>}
            </span>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="page fade-in">
      <div className="page-head">
        <h2>设置</h2>
        <span className="sub">AI · 朗读 · 节奏 · 数据</span>
      </div>

      {msg && <div className="alert ok">{msg}</div>}
      {err && <div className="alert err">{err}</div>}

      {/* ---- 分步引导 ---- */}
      <div className="card">
        <div className="card-title">AI 设置引导</div>
        <div className="note" style={{ lineHeight: 1.9 }}>
          <strong>本地模型：</strong>启动 LM Studio / llama.cpp / Ollama → 添加或选择本地端点 → 读取模型 → 测试全部 → 分配角色。<br />
          <strong>云端 / 网关：</strong>添加云端端点（可选模板）→ 填 Base URL 与 API Key → 读取模型或手填模型名 → 测试全部 → 分配角色。<br />
          不配置 AI 也可完整使用：规则判分、智能计划、错题本、离线听写全部可用。
        </div>
        <div className="row" style={{ marginTop: 10, flexWrap: 'wrap' }}>
          <button className="btn sm" onClick={onOpenHelp}>打开使用教程</button>
          <button className="btn sm" disabled={busy} onClick={testAll}>测试全部</button>
        </div>
      </div>

      {/* ---- 本地模型 ---- */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <div className="card-title" style={{ margin: 0 }}>本地模型</div>
          <button className="btn sm" onClick={() => setDraft(emptyDraft('local'))}>添加本地端点</button>
        </div>
        <div className="list">
          {localProviders.map(renderProvider)}
          {localProviders.length === 0 && <div className="list-item"><span className="note">还没有本地端点</span></div>}
        </div>
      </div>

      {/* ---- 云端 / 网关 ---- */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <div className="card-title" style={{ margin: 0 }}>云端 / API 网关</div>
          <button className="btn sm" onClick={() => setDraft(emptyDraft('cloud'))}>添加云端端点</button>
        </div>
        <div className="chips" style={{ marginBottom: 10 }}>
          {(providers?.templates || []).map((t) => (
            <button
              key={t.id}
              className="chip"
              title={t.hint}
              onClick={() => applyTemplate(t.base_url, t.label)}
            >
              + {t.label}
            </button>
          ))}
        </div>
        <div className="list">
          {cloudProviders.map(renderProvider)}
          {cloudProviders.length === 0 && (
            <div className="list-item">
              <span className="note">
                {sys?.key_store_secure === false
                  ? '未配置云端端点。当前系统不支持 Windows DPAPI，API Key 仅做编码存储，不建议保存真实密钥。'
                  : '未配置云端端点。API Key 加密保存，界面仅显示掩码。'}
              </span>
            </div>
          )}
        </div>
        {sys?.key_store_secure === false && (
          <div className="alert warn" style={{ marginTop: 10 }}>
            当前平台未使用 Windows DPAPI，API Key 仅做 Base64 编码存储，不具备加密保护。
          </div>
        )}
      </div>

      {/* ---- 角色分工 ---- */}
      <div className="card">
        <div className="card-title">角色分工</div>
        <div className="note" style={{ marginBottom: 10 }}>
          各角色可指定不同端点与模型；留空则自动按「角色指定 → 本地 → 云端」选择。
        </div>
        {roleDefs.map((r) => {
          const active = providers?.active?.[r.key]
          const cur = providers?.roles?.[r.key] || ''
          const modelOverride = providers?.role_models?.[r.key] || ''
          const ready = Boolean(active?.provider && active?.model)
          return (
            <div className="field" key={r.key}>
              <label>
                {r.label} <span style={{ color: 'var(--muted)', fontWeight: 400 }}>— {r.desc}</span>
                <span className={`tag ${ready ? '' : 'grey'}`} style={{ marginLeft: 8 }}>
                  {ready ? `已就绪：${active?.model}` : '未就绪'}
                </span>
              </label>
              <div className="row">
                <select
                  value={cur}
                  disabled={busy}
                  onChange={async (e) => {
                    setBusy(true)
                    setErr('')
                    try {
                      // 不传 model：切换端点时保留已有模型覆盖（需要清空可在右侧输入框删除）
                      await api.setRole(r.key, e.target.value)
                      await load()
                    } catch (ex) {
                      setErr(ex instanceof Error ? ex.message : '保存角色失败')
                    } finally {
                      setBusy(false)
                    }
                  }}
                >
                  <option value="">（自动）</option>
                  {providers?.items.map((p) => (
                    <option key={p.name} value={p.name}>{p.label || p.name}</option>
                  ))}
                </select>
                <input
                  type="text"
                  className="mono"
                  value={modelOverride}
                  placeholder="模型覆盖（留空用端点模型）"
                  onChange={(e) => setProviders({
                    ...(providers as ProvidersResponse),
                    role_models: { ...(providers?.role_models || {}), [r.key]: e.target.value },
                  })}
                  onBlur={async (e) => {
                    const next = e.target.value.trim()
                    // 与服务器已保存值比较（onChange 已同步更新 modelOverride，不能拿它判断）
                    const saved = savedRoleModelsRef.current[r.key] || ''
                    if (next === saved.trim()) return
                    setBusy(true)
                    setErr('')
                    try {
                      await api.setRole(r.key, cur, next)
                      await load()
                    } catch (ex) {
                      setErr(ex instanceof Error ? ex.message : '保存模型覆盖失败')
                      await load()
                    } finally {
                      setBusy(false)
                    }
                  }}
                />
              </div>
            </div>
          )
        })}
      </div>

      {/* ---- 预算与用量 ---- */}
      <div className="card">
        <div className="card-title">预算与用量</div>
        <div className="grid-4" style={{ marginBottom: 12 }}>
          <div className="metric">
            <span className="n" style={{ fontSize: 20 }}>{budget?.calls ?? 0}</span>
            <span className="l">今日调用</span>
          </div>
          <div className="metric">
            <span className="n" style={{ fontSize: 20 }}>{budget?.ok ?? 0}/{budget?.calls ?? 0}</span>
            <span className="l">成功/总数</span>
          </div>
          <div className="metric">
            <span className="n" style={{ fontSize: 20 }}>{budget?.tokens ?? 0}</span>
            <span className="l">今日 tokens</span>
          </div>
          <div className="metric">
            <span className="n" style={{ fontSize: 20 }}>{budget?.cost ?? 0}</span>
            <span className="l">估算费用（{budget?.currency || 'CNY'}）</span>
          </div>
        </div>
        <div className="row">
          <div className="field">
            <label>每日 token 上限（0 = 不限制）</label>
            <input
              type="number"
              min={0}
              value={settings.budget_daily_tokens || '0'}
              onChange={(e) => setSettings({ ...settings, budget_daily_tokens: e.target.value })}
              onBlur={() => saveNumber('budget_daily_tokens', settings.budget_daily_tokens || '0', 0, 10000000, '每日 token 上限')}
            />
          </div>
          <div className="field">
            <label>每日估算费用上限（0 = 不限制）</label>
            <input
              type="number"
              min={0}
              step="0.01"
              value={settings.budget_daily_cost || '0'}
              onChange={(e) => setSettings({ ...settings, budget_daily_cost: e.target.value })}
              onBlur={() => saveNumber('budget_daily_cost', settings.budget_daily_cost || '0', 0, 1000000, '每日费用上限')}
            />
          </div>
        </div>
        <div className="note">
          云端端点超过预算时自动降级到本地端点或规则引擎。计价在编辑端点的「价格 JSON」中按模型填写
          （例如 {'{"deepseek-chat":{"input":0.5,"output":2}}'}，单位：每百万 token，标注为估算）。
          {budget?.exceeded && <strong style={{ color: 'var(--bad)' }}> 今日预算已用完，云端调用已降级。</strong>}
        </div>
        <div className="row" style={{ marginTop: 10, flexWrap: 'wrap' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>自定义 CA 证书路径（可选）</label>
            <input
              type="text"
              className="mono"
              value={settings.custom_ca_file || ''}
              onChange={(e) => setSettings({ ...settings, custom_ca_file: e.target.value })}
              placeholder="例如 C:\certs\gateway-ca.pem"
              onBlur={(e) => {
                const next = e.target.value.trim()
                if (next !== (savedCaRef.current || '')) save({ custom_ca_file: next })
              }}
            />
          </div>
          <div className="field" style={{ marginBottom: 0, maxWidth: 280 }}>
            <label>云端上下文外发确认</label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 7, cursor: 'pointer', fontWeight: 400 }}>
              <input
                type="checkbox"
                style={{ width: 'auto' }}
                checked={settings.cloud_share_consent === '1'}
                onChange={(e) => save({ cloud_share_consent: e.target.checked ? '1' : '0' })}
              />
              允许把当前页面上下文发送给云端模型
            </label>
          </div>
        </div>
      </div>

      {/* ---- AI 状态与日志 ---- */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div className="card-title" style={{ margin: 0 }}>AI 状态与调用日志</div>
          <button className="btn sm" onClick={() => setShowLogs(!showLogs)}>
            {showLogs ? '收起' : `查看日志（${logs.length}）`}
          </button>
        </div>
        <div className="row" style={{ marginTop: 10, flexWrap: 'wrap' }}>
          {providers && ![...localProviders, ...cloudProviders].some((x) => x.enabled && x.model) && (
            <div className="note">还没有可用模型：配置端点并选择模型后即可使用 AI 批改与讲解。</div>
          )}
          {logs.length === 0 && !showLogs && <div className="note">暂无 AI 调用记录。</div>}
        </div>
        {showLogs && (
          <>
            {logs.length === 0 && <div className="note">暂无调用记录。</div>}
            <div className="list" style={{ marginTop: 10, maxHeight: 260, overflowY: 'auto' }}>
              {logs.map((l) => (
                <div className="list-item" key={l.id}>
                  <span className={`tag ${l.ok ? '' : 'red'}`}>{l.ok ? '成功' : '失败'}</span>
                  <span className="w" style={{ minWidth: 70, cursor: 'default' }}>{l.role}</span>
                  <span className="m">
                    {l.provider} · {l.model || '—'} · {l.elapsed_ms}ms
                    {(l.prompt_tokens || 0) + (l.out_tokens || 0) > 0
                      && ` · ${(l.prompt_tokens || 0) + (l.out_tokens || 0)} tokens${l.estimated ? '（估算）' : ''}`}
                    {l.error ? ` · ${l.error.slice(0, 80)}` : ''}
                  </span>
                </div>
              ))}
            </div>
            <button
              className="btn sm"
              style={{ marginTop: 10 }}
              disabled={busy}
              onClick={async () => {
                setBusy(true)
                setErr('')
                try {
                  await api.clearAiLogs()
                  await load()
                  flash('日志已清空')
                } catch (ex) {
                  setErr(ex instanceof Error ? ex.message : '清空失败')
                } finally {
                  setBusy(false)
                }
              }}
            >
              清空日志
            </button>
          </>
        )}
      </div>

      {/* ---- 朗读 ---- */}
      <div className="card">
        <div className="card-title">朗读</div>
        <div className="row">
          <div className="field">
            <label>在线音色（edge-tts 可用时生效）</label>
            <select
              value={settings.tts_voice || 'en-US-AriaNeural'}
              onChange={(e) => save({ tts_voice: e.target.value })}
            >
              {voices.map((v) => (
                <option key={v.id} value={v.id}>{v.label}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label>引擎</label>
            <select
              value={settings.tts_engine || 'auto'}
              onChange={(e) => save({ tts_engine: e.target.value })}
            >
              <option value="auto">自动（优先离线系统语音）</option>
              <option value="sapi">只用系统语音（离线）</option>
              <option value="edge" disabled={!ttsStatus?.edge_available}>在线 edge-tts（需联网）</option>
            </select>
          </div>
        </div>
        <div className="field">
          <label>默认语速：{settings.tts_rate || 0}%</label>
          <input
            type="range"
            min={-50}
            max={30}
            step={5}
            value={Number(settings.tts_rate || 0)}
            onChange={(e) => setSettings({ ...settings, tts_rate: e.target.value })}
            onMouseUp={() => save({ tts_rate: settings.tts_rate || '0' })}
            onTouchEnd={() => save({ tts_rate: settings.tts_rate || '0' })}
          />
        </div>
        <div className="field">
          <label style={{ display: 'flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
            <input
              type="checkbox"
              style={{ width: 'auto' }}
              checked={settings.auto_audio === '1'}
              onChange={(e) => save({ auto_audio: e.target.checked ? '1' : '0' })}
            />
            出题时自动朗读（拼写题与听写不自动读，避免泄露答案）
          </label>
        </div>
        {ttsStatus && (
          <div className="note">
            离线系统语音：{ttsStatus.offline_ready
              ? `可用（${ttsStatus.english_voice || '系统语音'}）`
              : '未检测到英语语音，听写可能无法出声；请在 Windows 设置中安装英语语音包。'}
            {' '}
            <button
              className="btn sm"
              style={{ marginLeft: 6 }}
              onClick={async () => {
                try {
                  const v = await api.voices(true)
                  setVoices(v.presets)
                  setTtsStatus(v.status)
                  onSettingsSaved(settings)
                } catch (e) {
                  setErr(e instanceof Error ? e.message : '重新检测失败')
                }
              }}
            >
              重新检测
            </button>
            <br />
            在线朗读：{ttsStatus.edge_label || '未安装/未启用'}
          </div>
        )}
      </div>

      {/* ---- 节奏 ---- */}
      <div className="card">
        <div className="card-title">节奏</div>
        <div className="row">
          <div className="field">
            <label>每天新词上限</label>
            <input
              type="number"
              min={0}
              max={120}
              value={settings.new_per_day ?? '45'}
              onChange={(e) => setSettings({ ...settings, new_per_day: e.target.value })}
              onBlur={() => saveNumber('new_per_day', settings.new_per_day || '', 0, 120, '每天新词上限')}
            />
          </div>
          <div className="field">
            <label>每天复习上限</label>
            <input
              type="number"
              min={0}
              max={400}
              value={settings.review_per_day ?? '150'}
              onChange={(e) => setSettings({ ...settings, review_per_day: e.target.value })}
              onBlur={() => saveNumber('review_per_day', settings.review_per_day || '', 0, 400, '每天复习上限')}
            />
          </div>
          <div className="field">
            <label>每日可用分钟</label>
            <input
              type="number"
              min={5}
              max={240}
              value={settings.daily_minutes ?? '60'}
              onChange={(e) => setSettings({ ...settings, daily_minutes: e.target.value })}
              onBlur={() => saveNumber('daily_minutes', settings.daily_minutes || '', 5, 240, '每日可用分钟')}
            />
          </div>
        </div>
        <div className="row">
          <div className="field">
            <label>考试日期（可选）</label>
            <input
              type="date"
              value={settings.exam_date || ''}
              onChange={(e) => setSettings({ ...settings, exam_date: e.target.value })}
              onBlur={() => save({ exam_date: (settings.exam_date || '').trim() })}
            />
          </div>
          <div className="field">
            <label>跳过词频排名前 N 的基础词（0 = 不跳过）</label>
            <input
              type="number"
              min={0}
              max={1000000}
              value={settings.skip_below_rank ?? '1500'}
              onChange={(e) => setSettings({ ...settings, skip_below_rank: e.target.value })}
              onBlur={() => saveNumber('skip_below_rank', settings.skip_below_rank ?? '', 0, 1000000, '跳过词频排名')}
            />
          </div>
        </div>
        <div className="note">每日计划会按可用时长与到期量自动分配任务；学习状态可在「计划」页提交调整。</div>
      </div>

      {/* ---- 数据与备份 ---- */}
      <div className="card">
        <div className="card-title">数据与备份</div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button className="btn" onClick={exportBackup}>导出 JSON 备份</button>
          <button className="btn" onClick={() => fileRef.current?.click()}>恢复备份</button>
          <input
            ref={fileRef}
            type="file"
            accept=".json"
            style={{ display: 'none' }}
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) importBackup(f)
              e.target.value = ''
            }}
          />
        </div>
        <div className="note" style={{ marginTop: 8 }}>
          备份包含词库、卡片、作答与反馈记录、句子和设置；<strong>不包含 API Key</strong>。
        </div>
      </div>

      {/* ---- 关于 ---- */}
      <div className="card">
        <div className="card-title">关于</div>
        <div className="note" style={{ lineHeight: 1.9 }}>
          Tidelex英语学习站 {sys?.version ? `v${sys.version}` : ''} · MIT 开源 · 本地优先<br />
          数据目录：<code>{sys?.data_dir || '—'}</code><br />
          当前词库：{sys?.wordbooks ?? 0} 本 · 界面内「使用教程」可离线查阅所有操作说明。
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn sm" onClick={onOpenHelp}>使用教程</button>
        </div>
      </div>

      {/* ---- 编辑端点弹窗 ---- */}
      {draft && (
        <div
          style={{
            position: 'fixed', inset: 0, background: 'rgba(31,31,29,.35)',
            display: 'grid', placeItems: 'center', zIndex: 80, padding: 20,
          }}
          onClick={() => setDraft(null)}
        >
          <div
            className="card"
            style={{ width: '100%', maxWidth: 560, margin: 0, maxHeight: '88vh', overflowY: 'auto' }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="card-title">{draft.isNew ? '添加端点' : '编辑端点'}</div>
            <div className="row">
              <div className="field">
                <label>显示名</label>
                <input type="text" value={draft.label} onChange={(e) => setDraft({ ...draft, label: e.target.value })} />
              </div>
              <div className="field">
                <label>类型</label>
                <select value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as 'local' | 'cloud' })}>
                  <option value="local">本地模型</option>
                  <option value="cloud">云端 / API 网关</option>
                </select>
              </div>
            </div>
            <div className="field">
              <label>Base URL</label>
              <input
                type="text"
                className="mono"
                value={draft.base_url}
                onChange={(e) => setDraft({ ...draft, base_url: e.target.value })}
                placeholder="http://127.0.0.1:1234/v1"
              />
            </div>
            <div className="field">
              <label>API Key（本地端点留空；编辑时留空表示不修改已存 Key）</label>
              <input
                type="password"
                value={draft.api_key}
                onChange={(e) => setDraft({ ...draft, api_key: e.target.value })}
                autoComplete="off"
                placeholder={draft.isNew ? '' : '已保存，留空不修改'}
              />
            </div>
            <div className="field">
              <label>模型名（可读取后选择，也可手填）</label>
              <div style={{ display: 'flex', gap: 6 }}>
                <input
                  type="text"
                  className="mono"
                  value={draft.model}
                  onChange={(e) => setDraft({ ...draft, model: e.target.value })}
                  placeholder="留空可先保存，稍后从端点读取"
                  style={{ flex: 1 }}
                />
                <button
                  className="btn sm"
                  style={{ flex: 'none' }}
                  onClick={async () => {
                    if (draft.isNew) {
                      setErr('请先保存端点，再读取模型列表')
                      return
                    }
                    try {
                      const r = await api.providerModels(draft.name)
                      setModelLists((prev) => ({ ...prev, [draft.name]: r.models }))
                      if (r.models.length) flash(`读到 ${r.models.length} 个模型`)
                      else setErr('端点没有返回模型，可手动填写模型名')
                    } catch (e) {
                      setErr(e instanceof Error ? e.message : '读取失败')
                    }
                  }}
                >
                  读取
                </button>
              </div>
              {(modelLists[draft.name] || []).length > 0 && (
                <select
                  value={draft.model}
                  onChange={(e) => setDraft({ ...draft, model: e.target.value })}
                  style={{ marginTop: 6 }}
                >
                  <option value="">（未选择）</option>
                  {modelLists[draft.name].map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              )}
            </div>
            <details>
              <summary style={{ cursor: 'pointer', fontSize: 12.5, color: 'var(--muted)' }}>高级设置</summary>
              <div className="row" style={{ marginTop: 10 }}>
                <div className="field">
                  <label>连接超时（秒）</label>
                  <input type="number" min={2} value={draft.connect_timeout} onChange={(e) => setDraft({ ...draft, connect_timeout: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>读取超时（秒）</label>
                  <input type="number" min={5} value={draft.read_timeout} onChange={(e) => setDraft({ ...draft, read_timeout: Number(e.target.value) })} />
                </div>
              </div>
              <div className="row">
                <div className="field">
                  <label>输出上限 max_tokens（0 = 自动）</label>
                  <input type="number" min={0} value={draft.max_tokens} onChange={(e) => setDraft({ ...draft, max_tokens: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>启用</label>
                  <select value={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: Number(e.target.value) })}>
                    <option value={1}>启用</option>
                    <option value={0}>停用</option>
                  </select>
                </div>
              </div>
              <div className="field">
                <label>价格 JSON（每百万 token，按模型计价，例如 {'{"model":{"input":1,"output":2}}'}）</label>
                <input type="text" className="mono" value={draft.price_json} onChange={(e) => setDraft({ ...draft, price_json: e.target.value })} />
              </div>
            </details>
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn pri" onClick={saveDraft} disabled={busy}>
                {busy ? <><span className="spin" />保存中</> : '保存'}
              </button>
              <button className="btn" onClick={() => setDraft(null)}>取消</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
