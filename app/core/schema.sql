-- Tidelex英语学习站数据结构
-- 约定：所有时间戳用 UTC ISO8601 文本；日期(yyyy-mm-dd)只在统计聚合时用本地日期。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 词条主表：来自 ECDICT 或用户导入
CREATE TABLE IF NOT EXISTS words (
    id            INTEGER PRIMARY KEY,
    headword      TEXT NOT NULL,
    sw            TEXT NOT NULL,              -- 小写去非字母数字，用于查词/去重
    lemma         TEXT,                       -- 原形；查 exchange 反查得到
    ipa_uk        TEXT,
    ipa_us        TEXT,
    trans_json    TEXT NOT NULL DEFAULT '[]', -- ["v. 拥抱","n. 拥抱"]
    def_en        TEXT,                       -- 英文释义（ECDICT definition）
    pos_json      TEXT NOT NULL DEFAULT '[]', -- [{"pos":"v","pct":60}]
    exchange      TEXT,                       -- ECDICT exchange 原始串
    freq_rank     INTEGER,                    -- frq，数字越小越常用
    collins       INTEGER,
    oxford        INTEGER,
    tags          TEXT NOT NULL DEFAULT '',   -- 空格分隔：cet4 cet6 ky
    is_phrase     INTEGER NOT NULL DEFAULT 0,
    UNIQUE(sw)
);
CREATE INDEX IF NOT EXISTS idx_words_headword ON words(headword);

-- 词本
CREATE TABLE IF NOT EXISTS wordbooks (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    kind          TEXT NOT NULL DEFAULT 'builtin', -- builtin | online | imported
    word_count    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT ''    -- ecdict | qwerty | user
);

-- 词本成员；释义/音标/词形可按词本覆盖（NULL 表示沿用 words 表）
CREATE TABLE IF NOT EXISTS wordbook_entries (
    wordbook_id   TEXT NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    word_id       INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL DEFAULT 0,  -- 词本内顺序（按词频/字母）
    sense_rank    INTEGER NOT NULL DEFAULT 0,  -- >0 表示常考义项序号
    trans_json    TEXT,
    pos_json      TEXT,
    ipa_uk        TEXT,
    ipa_us        TEXT,
    exchange      TEXT,
    tags          TEXT,
    PRIMARY KEY (wordbook_id, word_id)
);
CREATE INDEX IF NOT EXISTS idx_wbe_wordbook ON wordbook_entries(wordbook_id, seq);

-- 卡片：每 (wordbook, word) 一张，FSRS 状态
CREATE TABLE IF NOT EXISTS cards (
    id            INTEGER PRIMARY KEY,
    wordbook_id   TEXT NOT NULL,
    word_id       INTEGER NOT NULL,
    state         INTEGER NOT NULL DEFAULT 1, -- fsrs.State.Learning=1
    step          INTEGER,
    stability     REAL,
    difficulty    REAL,
    due           TEXT NOT NULL,
    last_review   TEXT,
    reps          INTEGER NOT NULL DEFAULT 0,
    lapses        INTEGER NOT NULL DEFAULT 0,
    suspended     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    UNIQUE(wordbook_id, word_id)
);
CREATE INDEX IF NOT EXISTS idx_cards_due ON cards(wordbook_id, due) WHERE suspended = 0;

-- 每次评分；client_token 用于客户端幂等去重（空串不参与唯一约束）
CREATE TABLE IF NOT EXISTS reviews (
    id            INTEGER PRIMARY KEY,
    card_id       INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    rating        INTEGER NOT NULL,           -- 1 Again 2 Hard 3 Good 4 Easy
    mode          TEXT NOT NULL,              -- recognize | spell | recall | dictation
    correct       INTEGER NOT NULL DEFAULT 1,
    elapsed_ms    INTEGER NOT NULL DEFAULT 0,
    answer        TEXT,
    reviewed_at   TEXT NOT NULL,
    client_token  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reviews_time ON reviews(reviewed_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reviews_client_token
    ON reviews(client_token) WHERE client_token <> '';

-- 作答明细（拼写/回忆/翻译），供 AI 复盘
CREATE TABLE IF NOT EXISTS attempts (
    id            INTEGER PRIMARY KEY,
    review_id     INTEGER REFERENCES reviews(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,              -- spell | recall | translate
    prompt        TEXT NOT NULL,
    expected      TEXT NOT NULL DEFAULT '',
    answer        TEXT NOT NULL DEFAULT '',
    verdict       TEXT NOT NULL DEFAULT '',   -- exact | near | wrong
    score         REAL,
    feedback_json TEXT,
    created_at    TEXT NOT NULL
);

-- 句子库（长难句、例句、翻译练习）
CREATE TABLE IF NOT EXISTS sentences (
    id            INTEGER PRIMARY KEY,
    en            TEXT NOT NULL,
    zh            TEXT,                       -- 参考译文，可空
    source        TEXT NOT NULL DEFAULT '',   -- 2019-text3 / ai-generated
    level         TEXT NOT NULL DEFAULT 'mid',-- easy | mid | hard
    notes         TEXT,                       -- 结构解析（AI 生成后缓存）
    created_at    TEXT NOT NULL,
    word_count    INTEGER NOT NULL DEFAULT 0,
    practice_count INTEGER NOT NULL DEFAULT 0,
    best_score    REAL,
    last_practiced TEXT,
    zh_engine     TEXT NOT NULL DEFAULT '',
    favorite      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sentences_source ON sentences(source);

-- 句子练习记录（每次翻译作答）
CREATE TABLE IF NOT EXISTS sentence_practice (
    id            INTEGER PRIMARY KEY,
    sentence_id   INTEGER NOT NULL REFERENCES sentences(id) ON DELETE CASCADE,
    direction     TEXT NOT NULL,              -- en2zh | zh2en
    answer        TEXT NOT NULL DEFAULT '',
    score         REAL,
    engine        TEXT NOT NULL DEFAULT '',   -- ai | rule
    feedback_json TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spractice_sentence ON sentence_practice(sentence_id, created_at);

-- 句子 <-> 词 关联，用于"这个词在真题里长啥样"
CREATE TABLE IF NOT EXISTS sentence_words (
    sentence_id   INTEGER NOT NULL REFERENCES sentences(id) ON DELETE CASCADE,
    word_id       INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    PRIMARY KEY (sentence_id, word_id)
);

-- 真题套卷记录
CREATE TABLE IF NOT EXISTS exams (
    id            INTEGER PRIMARY KEY,
    exam_date     TEXT NOT NULL,
    paper         TEXT NOT NULL DEFAULT '',   -- 2019英一 / 自拟
    qtype         TEXT NOT NULL,              -- 完形 阅读 新题型 翻译 写作
    total         INTEGER NOT NULL,
    correct       INTEGER NOT NULL,
    causes        TEXT NOT NULL DEFAULT '',   -- 逗号分隔tags
    note          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

-- AI 调用审计
CREATE TABLE IF NOT EXISTS ai_logs (
    id            INTEGER PRIMARY KEY,
    role          TEXT NOT NULL,              -- grade | explain | report | chat | translate_batch
    provider      TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    ok            INTEGER NOT NULL DEFAULT 0,
    elapsed_ms    INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    out_tokens    INTEGER NOT NULL DEFAULT 0,
    fallback      TEXT NOT NULL DEFAULT '',   -- 走了哪级降级：cloud->local->rule
    error         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    estimated     INTEGER NOT NULL DEFAULT 0, -- usage 缺失时为 1（本地估算）
    est_cost      REAL NOT NULL DEFAULT 0     -- 按用户填的单价估算
);

-- 键值设置
CREATE TABLE IF NOT EXISTS settings (
    key           TEXT PRIMARY KEY,
    value         TEXT NOT NULL
);

-- provider 配置（设置页可改，key 加密存储且从不回传明文）
-- model 允许为空：由用户从端点实际提供的模型列表里挑选。
CREATE TABLE IF NOT EXISTS providers (
    name          TEXT PRIMARY KEY,
    label         TEXT NOT NULL DEFAULT '',
    kind          TEXT NOT NULL DEFAULT 'local',   -- local | cloud
    base_url      TEXT NOT NULL,
    api_key       TEXT NOT NULL DEFAULT '',        -- 旧字段：迁移后清空
    api_key_enc   TEXT NOT NULL DEFAULT '',        -- DPAPI / KeyStore 密文
    model         TEXT NOT NULL DEFAULT '',
    timeout       INTEGER NOT NULL DEFAULT 60,
    enabled       INTEGER NOT NULL DEFAULT 1,
    max_tokens    INTEGER NOT NULL DEFAULT 0,
    connect_timeout INTEGER NOT NULL DEFAULT 10,
    read_timeout  INTEGER NOT NULL DEFAULT 180,
    price_json    TEXT NOT NULL DEFAULT '{}',      -- 按模型计价的 JSON
    consent_at    TEXT NOT NULL DEFAULT ''         -- 云端外发确认时间
);

-- 角色 -> provider（model 留空表示使用端点默认模型）
CREATE TABLE IF NOT EXISTS role_map (
    role          TEXT PRIMARY KEY,
    provider      TEXT NOT NULL,
    model         TEXT NOT NULL DEFAULT ''
);

-- 单词 AI 精讲缓存（键含 prompt_version 与模型标识）
CREATE TABLE IF NOT EXISTS ai_word_cards (
    id            INTEGER PRIMARY KEY,
    word_id       INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    model_key     TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '1',
    payload_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    UNIQUE(word_id, model_key, prompt_version)
);

-- 用户主动反馈：签到、单点反馈、自由文本
CREATE TABLE IF NOT EXISTS feedback (
    id            INTEGER PRIMARY KEY,
    created_at    TEXT NOT NULL,
    local_date    TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',      -- checkin | card | review | assistant | weekly
    target_type   TEXT NOT NULL DEFAULT '',      -- word | sentence | plan | overview
    target_id     TEXT NOT NULL DEFAULT '',
    content       TEXT NOT NULL DEFAULT '',
    mood          INTEGER,                       -- 1..5
    available_minutes INTEGER,
    tags          TEXT NOT NULL DEFAULT ''       -- 逗号分隔：hard|easy|forget|example
);

-- 计划调整记录：只存建议，用户确认后 status=applied，可撤销
CREATE TABLE IF NOT EXISTS plan_adjustments (
    id            INTEGER PRIMARY KEY,
    date          TEXT NOT NULL,                 -- 本地日期 yyyy-mm-dd
    before_json   TEXT NOT NULL,
    after_json    TEXT NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    engine        TEXT NOT NULL DEFAULT 'rule',  -- ai | rule
    status        TEXT NOT NULL DEFAULT 'pending', -- pending | applied | rejected | rolled_back
    created_at    TEXT NOT NULL,
    decided_at    TEXT NOT NULL DEFAULT '',
    rolled_back_at TEXT NOT NULL DEFAULT '',
    feedback_id   INTEGER REFERENCES feedback(id) ON DELETE SET NULL
);

-- 每日学习计划快照（按天一条，调整生效时更新）
CREATE TABLE IF NOT EXISTS daily_plans (
    date          TEXT PRIMARY KEY,
    plan_json     TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'rule',  -- rule | ai | adjusted
    updated_at    TEXT NOT NULL
);

-- AI 助教对话记录
CREATE TABLE IF NOT EXISTS chat_messages (
    id            INTEGER PRIMARY KEY,
    role          TEXT NOT NULL,                 -- user | assistant
    content       TEXT NOT NULL,
    engine        TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

-- 生成练习记录（AI 或规则出的题）
CREATE TABLE IF NOT EXISTS generated_items (
    id            INTEGER PRIMARY KEY,
    word_id       INTEGER,
    kind          TEXT NOT NULL DEFAULT 'cloze', -- cloze | translate
    payload_json  TEXT NOT NULL,
    engine        TEXT NOT NULL DEFAULT 'rule',
    model         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
