-- PC 연결에 별명 칸을 따로 둔다.
--
-- 지금까지 label 한 칸이 컴퓨터가 알려 준 이름과 주인의 별명을 함께 들었다.
-- 그 결과 "이름 바꾸기"가 컴퓨터가 알려 준 원래 이름을 덮었다. 이제 label 은
-- 컴퓨터가 알려 준 원래 이름만 들고, 주인이 붙인 별명은 alias 에 둔다.
--
-- 빈 값을 허용한다: 별명이 없는 PC 는 alias 가 NULL 이다. 기존 행은 그대로
-- 두고 옮기지 않는다(이미 바꿔 둔 label 을 자동으로 쪼개지 않는다).
ALTER TABLE pc_device_links ADD COLUMN alias TEXT;
