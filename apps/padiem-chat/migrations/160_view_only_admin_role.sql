-- #9555 0단계: 보기 전용 관리자 역할(VIEW_ONLY)을 역할 표가 받아들이게 한다.
--
-- 052가 만든 두 표의 CHECK 제약은 'ADMIN', 'SUPER_ADMIN'만 받는다. SQLite는
-- 제약을 고치는 ALTER가 없으므로, 같은 모양의 새 표에 CHECK만 넓혀 행을 옮기고
-- 이름을 되돌린다. 인덱스와 외래 키(users.id ON DELETE CASCADE)는 그대로 유지하고,
-- 감사 표의 before/after 기록도 옮긴다.
PRAGMA foreign_keys = OFF;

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
PRAGMA foreign_keys = ON;
