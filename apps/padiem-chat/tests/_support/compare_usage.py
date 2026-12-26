"""실사용량 게이트 호출과 이력 DB에 실제 남은 세 카운터를 함께 검증한다."""
from datetime import datetime, timezone

from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.usage_gate import D1UsageCounterStore, UsageGate

from _support.turn_save import OWNER


class MeasuredUsage(UsageGate):
    def __init__(self, db, owner=OWNER):
        self.owner = owner
        self.db = db
        self.attempts = 0
        # 게이트만 실제 계수 모드다. 앱과 모델은 계속 시험 대역을 사용한다.
        settings = Settings.from_values(
            runtime_mode="b14", b14_base_url="https://usage.example",
            quota_salt="local-comparison-fixture-not-a-real-secret",
        )
        super().__init__(settings, D1UsageCounterStore(SqliteD1(db)),
                         clock=lambda: datetime(2026, 1, 1, 12, tzinfo=timezone.utc))

    async def authorize(self, **who):
        self.attempts += 1
        return await super().authorize(**who)

    @property
    def calls(self):
        rows = self.db.execute(
            "SELECT subject_key, bucket_type, request_count FROM live_usage_buckets ORDER BY bucket_type"
        )
        expected = [(self.owner, "day", self.attempts), ("global", "global_day", self.attempts),
                    (self.owner, "minute", self.attempts)] if self.attempts else []
        assert [tuple(row) for row in rows] == expected
        return self.attempts
