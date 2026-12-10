-- Lovetree #2528: the translate ledger keeps the request grade (user_tier) next to
-- each call: free | plus | pro | max | admin. Rows written before this column
-- existed carry the default, so the default backfills them. The CHECK
-- keeps the tier a closed category, never caller-supplied free text. Only the
-- grade label is stored; no content, no user hash.
-- Migration 0014, applied after 0013 (#9750 took that number first). Applied by the
-- same name-ordered migration appliers as 0010 and 0012; handlers only insert the
-- validated value.
-- lovetree_assistant_calls is left alone here: its tier-adjacent columns are its
-- own 0012 and 0013 migrations.

ALTER TABLE translate_calls
    ADD COLUMN tier TEXT NOT NULL DEFAULT 'free'
    CHECK (tier IN ('free', 'plus', 'pro', 'max', 'admin'));
