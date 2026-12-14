-- #9864 PR2: BYOK 감사 기록에 쓰는 범위와 등급 칸을 더한다.
-- 키 원문·봉투·주소 칸은 여전히 없다. 값의 어휘(나만/공용/등급별, 등급)는
-- 애플리케이션이 검증해 넣는다.
ALTER TABLE chat_custom_credential_events ADD COLUMN scope TEXT;
ALTER TABLE chat_custom_credential_events ADD COLUMN tier TEXT;
