-- #9591 1단계: assistant 턴의 상태를 칸으로 구분한다.
--
-- 값을 세 가지로 제한한다. 'complete'는 끝까지 받은 답이며 기존 행은 전부
-- 이 값을 받는다. 'partial'은 도중 끊기기 전까지 받은 답이고, 'failed'는
-- 답 없이 실패 문구만 저장된 턴이다.
--
-- 실패 턴 구분은 이제 이 칸이 맡는다. 다만 이 마이그레이션 전에 실패
-- 문구로 저장된 예전 행은 'complete'로 남으므로, 내용 문구 대조는 예전
-- 행을 위해 코드에 함께 남는다. NULL이 될 수 없는 칸이라 어느 저장 경로도
-- 상태를 빠뜨린 행을 만들지 못한다.

ALTER TABLE messages
    ADD COLUMN status TEXT NOT NULL DEFAULT 'complete'
    CHECK (status IN ('complete', 'partial', 'failed'));
