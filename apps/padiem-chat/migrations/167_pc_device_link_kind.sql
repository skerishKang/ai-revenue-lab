-- #9758 2단계: 연결 기기의 종류를 링크 행에 적는다.
--
-- 값은 둘로 제한한다. 'pc'는 기존 PC 연결이며 기존 행은 전부 이 값을
-- 받는다. 'phone'은 휴대폰(Termux 커넥터) 연결로, 페어링 claim의
-- 선택 필드가 보낸 경우에만 적힌다. 종류가 없는 구 커넥터의 claim은
-- 지금처럼 PC로 취급된다.

ALTER TABLE pc_device_links
    ADD COLUMN device_kind TEXT NOT NULL DEFAULT 'pc'
    CHECK (device_kind IN ('pc', 'phone'));
