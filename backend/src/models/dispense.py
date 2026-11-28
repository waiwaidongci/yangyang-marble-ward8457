from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class DispenseOrder(Base):
    """一次整袋发料请求；用幂等键保证重试不重复扣件。"""

    __tablename__ = 'dispense_orders'
    __table_args__ = (UniqueConstraint('run_id', 'idempotency_key', name='uq_dispense_run_idempotency'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    planned_band_keys: Mapped[list] = mapped_column(JSON)
    rework_ratio: Mapped[float] = mapped_column()
    rework_cap: Mapped[float] = mapped_column()
    issued_pieces: Mapped[int] = mapped_column()
    note: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))


class DispenseLine(Base):
    """发料单内的整袋明细，一袋对应建议切法中的一个 ready 组。"""

    __tablename__ = 'dispense_lines'

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey('dispense_orders.id'), index=True)
    group_id: Mapped[str] = mapped_column(String(32))
    group_pieces: Mapped[int] = mapped_column()
    piece_ids: Mapped[list] = mapped_column(JSON)
