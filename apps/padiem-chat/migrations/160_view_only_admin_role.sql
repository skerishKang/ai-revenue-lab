-- #9555 0단계: 보기 전용 관리자 역할(VIEW_ONLY)을 역할 표가 받아들이게 한다.
--
-- 052가 만든 두 표의 CHECK 제약은 'ADMIN', 'SUPER_ADMIN'만 받는다. SQLite는
-- 제약을 고치는 ALTER가 없으므로, 같은 모양의 새 표에 CHECK만 넓혀 행을 옮기고
-- 이름을 되돌린다. 이름 되돌림은 스키마의 다른 트리거를 다시 컴파일하는데
-- (SQLite 3.25+), 063을 아직 못 본 데이터베이스의 트리거 중에는 아직 없는 열을
-- 참조하는 몸통이 있어 그대로면 이 마이그레이션이 실패한다. 그래서 이름
-- 되돌림 동안만 legacy_alter_table로 다른 개체를 건드리지 않게 한다.
PRAGMA foreign_keys = OFF;
PRAGMA legacy_alter_table = ON;

CREATE TABLE IF NOT EXISTS platform_admin_roles_new (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'SUPER_ADMIN', 'VIEW_ONLY')),
    granted_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO platform_admin_roles_new (user_id, role, granted_by, created_at, updated_at)
SELECT user_id, role, granted_by, created_at, updated_at FROM platform_admin_roles;

DROP TABLE platform_admin_roles;
ALTER TABLE platform_admin_roles_new RENAME TO platform_admin_roles;

CREATE INDEX IF NOT EXISTS idx_platform_admin_roles_role
ON platform_admin_roles (role);

CREATE TABLE IF NOT EXISTS platform_admin_role_audit_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_user_id TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    previous_role TEXT CHECK (previous_role IS NULL OR previous_role IN ('ADMIN', 'SUPER_ADMIN', 'VIEW_ONLY')),
    current_role TEXT CHECK (current_role IS NULL OR current_role IN ('ADMIN', 'SUPER_ADMIN', 'VIEW_ONLY')),
    changed_at TEXT NOT NULL
);

INSERT INTO platform_admin_role_audit_new (id, target_user_id, actor_user_id, previous_role, current_role, changed_at)
SELECT id, target_user_id, actor_user_id, previous_role, current_role, changed_at
FROM platform_admin_role_audit;

DROP TABLE platform_admin_role_audit;
ALTER TABLE platform_admin_role_audit_new RENAME TO platform_admin_role_audit;

CREATE INDEX IF NOT EXISTS idx_platform_admin_role_audit_target
ON platform_admin_role_audit (target_user_id, changed_at DESC);

PRAGMA foreign_key_check;
PRAGMA legacy_alter_table = OFF;
PRAGMA foreign_keys = ON;
