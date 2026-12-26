from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class NwdConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = False
    revision: int = 0
    epoch: int = 0
    service_tier: Literal["default", "fast"] = "default"
    test_mode: bool = False
    horizon: str = "本美股交易日的信息驱动机会；不以跨日长期兑现替代当前时效。仅实验判断，无订单。"

    @property
    def freshness_seconds(self) -> int:
        return 90 if self.test_mode else 60


class W4NResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["PASS", "DROP"]
    reason: str = Field(min_length=1)
    target_ticker: str | None

    @model_validator(mode="after")
    def target_shape(self):
        if self.decision == "DROP" and self.target_ticker is not None:
            raise ValueError("DROP requires null target")
        if self.decision == "PASS" and not self.target_ticker:
            raise ValueError("PASS requires one target; DROP requires null")
        if self.target_ticker:
            self.target_ticker = self.target_ticker.strip().upper()
            if not self.target_ticker:
                raise ValueError("empty target")
        return self


class Publication(BaseModel):
    lower: datetime
    upper: datetime
    precision: Literal["second", "minute"]
    evidence: str
    first_seen_at: datetime | None = None

    def deadline(self, seconds: int) -> datetime:
        # A minute-only timestamp starts at :00. Observation can only shorten the window.
        anchor = self.lower
        if self.first_seen_at is not None:
            anchor = min(anchor, self.first_seen_at)
        return anchor + timedelta(seconds=seconds)

    def admission(self, now: datetime, seconds: int = 60) -> str | None:
        if (now - self.lower).total_seconds() < -2:
            return "FUTURE_PUBLICATION"
        return "EXPIRED" if now > self.deadline(seconds) else None
