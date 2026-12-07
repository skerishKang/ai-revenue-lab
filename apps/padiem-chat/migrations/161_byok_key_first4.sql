-- #9346 BYOK 1단계: 화면 표시를 앞 4자리·뒤 4자리로 하기 위해 가린 값을
-- 저장한다. 원문 키는 쓰지 않고, 기존 행은 NULL로 두어 뒤 4자리만 보인다.
-- 봉투를 푸는 읽기를 늘리지 않기 위해 채움은 다음 저장 때만 일어난다.
-- Application order: after 064. Additive only; no existing row is rewritten.
PRAGMA foreign_keys = ON;

ALTER TABLE chat_custom_provider_credentials ADD COLUMN key_first4 TEXT;
