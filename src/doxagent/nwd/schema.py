from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class NwdConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = False
    revision: int = 0
    epoch: int = 0
    service_tier: Literal["default", "fast"] = "default"
    horizon: str = "本美股交易日的信息驱动机会；不以跨日长期兑现替代当前时效。仅实验判断，无订单。"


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

    def admission(self, now: datetime) -> str | None:
        age = (now - self.lower).total_seconds()
        if age < -2:
            return "FUTURE_PUBLICATION"
        if age <= 60:
            return None
        return "EXPIRED" if (now - self.upper).total_seconds() > 60 else "TIME_UNCERTAIN"
