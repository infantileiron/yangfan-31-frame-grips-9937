from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class DispatchAssignment(Base):
    """样框台架分派记录：每个样框在一次计算单中只能被分派一次。

    gear 取值：
    - ``fine``   细档台架（占用全局 20 个细档名额）；
    - ``coarse`` 粗档台架（不占细档名额）；
    - ``manual`` 粗档分不清且细档名额不足，或样框本身不可执行，转人工。
    """

    __tablename__ = "dispatch_assignments"
    __table_args__ = (
        UniqueConstraint("run_id", "sample_id", name="one_assignment_per_run_sample"),
        Index("ix_dispatch_run_gear", "run_id", "gear"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"))
    sample_id: Mapped[str] = mapped_column(String(120))
    gear: Mapped[str] = mapped_column(String(10))
    is_small_pad: Mapped[bool] = mapped_column(default=False)
    staged_loads_n: Mapped[list | None] = mapped_column(JSON, nullable=True)
    staged_pressures_kpa: Mapped[list | None] = mapped_column(JSON, nullable=True)
    total_pad_area_cm2: Mapped[float]
    # 不可执行（补做试片、超压痕限值）的样框没有建议预压，允许为空。
    proposed_kpa: Mapped[float | None] = mapped_column(nullable=True)
    manual_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewer: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
