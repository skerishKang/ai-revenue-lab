-- #9824 후속: assistant 턴의 출처 목록을 함께 저장한다.
--
-- 실시간 답은 검증된 출처를 실어 보내지만 저장된 답에는 남지 않아,
-- 대화를 다시 열면 출처 요약이 사라졌다. 출처는 표시용 JSON 배열
-- (url·title·retrieved_at 최대 10개)로만 남긴다. 허용할 수 있는
-- 칸이 없는 DB에서는 턴을 저장하되 출처만 빠뜨린다(코드 쪽 처리).
-- 기존 행은 NULL이며 불러오기는 출처 키를 생략한다.
-- Source migration only: applying it is a separate release action.

ALTER TABLE messages
    ADD COLUMN sources TEXT;
