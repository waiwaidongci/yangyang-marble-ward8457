from pydantic import BaseModel, ConfigDict, Field

from src.constants.workflow import DispenseStatus, TrialResult


class TrialCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    piece_id: str = Field(min_length=1, max_length=40)
    band_key: str = Field(min_length=1, max_length=32)
    result: TrialResult


class TrialBatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    trials: list[TrialCreate] = Field(min_length=1, max_length=500)


class TrialInfo(BaseModel):
    id: int
    run_id: int
    piece_id: str
    lot_id: str
    band_key: str
    result: TrialResult
    created_at: str


class DispenseCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    idempotency_key: str = Field(min_length=4, max_length=64)
    planned_band_keys: list[str] = Field(default_factory=list, max_length=20)


class DispenseLineInfo(BaseModel):
    group_id: str
    group_pieces: int
    piece_ids: list[str]


class DispenseInfo(BaseModel):
    order_id: int
    idempotency_key: str
    status: DispenseStatus
    planned_band_keys: list[str]
    rework_ratio: float
    rework_cap: float
    issued_pieces: int
    note: str
    lines: list[DispenseLineInfo]
    created_at: str
