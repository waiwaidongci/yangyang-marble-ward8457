from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class TrialRecord(Base):
    """逐件盲拼补录：某留出单件在某合并距离档位的试拼结果。"""

    __tablename__ = 'trial_records'
    __table_args__ = (UniqueConstraint('run_id', 'piece_id', 'band_key', name='uq_trial_run_piece_band'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    piece_id: Mapped[str] = mapped_column(String(40))
    lot_id: Mapped[str] = mapped_column(String(40), index=True)
    band_key: Mapped[str] = mapped_column(String(32), index=True)
    result: Mapped[str] = mapped_column(String(16))
    recorded_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
