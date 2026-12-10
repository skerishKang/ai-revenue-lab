-- #9698: translate operational metadata and shared daily usage only.
-- Applied by the D1 provision gate or local startup migration. Request handlers
-- never create or mutate this schema. Source text, translated text and the
-- user hash deliberately have no columns here.

CREATE TABLE IF NOT EXISTS translate_calls (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL CHECK (app_id = 'lovetree'),
    content_type TEXT NOT NULL CHECK (content_type IN ('title', 'comment')),
    source_lang TEXT CHECK (source_lang IS NULL OR source_lang IN ('ko', 'en', 'ja', 'th')),
    detected_lang TEXT CHECK (detected_lang IS NULL OR detected_lang IN ('ko', 'en', 'ja', 'th')),
    target_lang TEXT NOT NULL CHECK (target_lang IN ('ko', 'en', 'ja', 'th')),
    status TEXT NOT NULL CHECK (status IN ('ok', 'unavailable', 'limited')),
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    source_chars INTEGER NOT NULL CHECK (source_chars >= 0),
    translated_chars INTEGER NOT NULL CHECK (translated_chars >= 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS translate_usage (
    app_id TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL CHECK (calls >= 1),
    PRIMARY KEY (app_id, day)
);
