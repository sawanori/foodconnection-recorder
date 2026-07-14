import enum
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import declarative_base, relationship


def _utc_now():
    """Return the current UTC time as a timezone-aware datetime."""
    return datetime.now(timezone.utc)


Base = declarative_base()


class JobStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RecordStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class ReplicationStatus(str, enum.Enum):
    """サイト複製ジョブのステータス"""
    PENDING = "pending"
    SCRAPING = "scraping"
    GENERATING = "generating"
    VERIFYING_1 = "verifying_1"
    VERIFYING_2 = "verifying_2"
    VERIFYING_3 = "verifying_3"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"  # 新規追加
    FAILED = "failed"


class JobModel(Base):  # type: ignore[misc, valid-type]
    # `declarative_base()` returns `Any` (no mypy plugin active for SQLAlchemy 2.0's
    # legacy Column-style declarative mapping), so mypy cannot validate `Base` as a
    # base class here. Migrating to `DeclarativeBase`/`Mapped[]` would fix this
    # properly but changes ORM metaclass behavior, which is out of scope for a
    # behavior-preserving lint cleanup.
    __tablename__ = "jobs"

    id = Column(String, primary_key=True)
    job_type = Column(String, default="bulk", nullable=False)  # "bulk" or "single"
    start_page = Column(Integer, nullable=True)  # NULLable for single URL mode
    end_page = Column(Integer, nullable=True)    # NULLable for single URL mode
    source_url = Column(String, nullable=True)   # For single URL mode
    output_dir = Column(String, nullable=False)
    # Without the (removed-in-2.0) SQLAlchemy mypy plugin, mypy can't infer that
    # `Column(Enum(JobStatus), ...)` maps to `JobStatus` at the instance level.
    status: JobStatus = Column(Enum(JobStatus), default=JobStatus.PENDING, nullable=False)  # type: ignore[assignment]
    total_items = Column(Integer, default=0, nullable=False)
    processed_items = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=_utc_now, nullable=False)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now, nullable=False)

    # リレーション
    records = relationship("RecordModel", back_populates="job", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Job(id={self.id}, status={self.status}, {self.processed_items}/{self.total_items})>"


class RecordModel(Base):  # type: ignore[misc, valid-type]
    # See JobModel's `Base` note above for why this suppression is needed.
    __tablename__ = "records"

    id = Column(String, primary_key=True)
    job_id = Column(String, ForeignKey("jobs.id"), nullable=False)
    shop_name = Column(String, nullable=True)  # 抽出前はNULL
    shop_name_sanitized = Column(String, nullable=True)
    shop_url = Column(String, nullable=True)
    detail_page_url = Column(String, nullable=False)
    video_filename = Column(String, nullable=True)
    screenshot_filename = Column(String, nullable=True)
    html_filename = Column(String, nullable=True)
    # See JobModel's `status` note above.
    status: RecordStatus = Column(Enum(RecordStatus), default=RecordStatus.PENDING, nullable=False)  # type: ignore[assignment]
    error_message = Column(String, nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=_utc_now, nullable=False)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now, nullable=False)

    # リレーション
    job = relationship("JobModel", back_populates="records")

    def __repr__(self):
        return f"<Record(id={self.id}, shop={self.shop_name}, status={self.status})>"


class ReplicationJobModel(Base):  # type: ignore[misc, valid-type]
    """サイト複製ジョブモデル"""
    # See JobModel's `Base` note above for why this suppression is needed.
    __tablename__ = "replication_jobs"

    id = Column(String, primary_key=True)
    input_folder = Column(String, nullable=False)  # 入力フォルダパス（.png含む）
    source_url = Column(String, nullable=True)  # 旧: 複製元URL（後方互換性のため残す）
    model_type = Column(String, nullable=True, default="claude")  # 使用するモデル（claude/gemini）
    # See JobModel's `status` note above.
    status: ReplicationStatus = Column(Enum(ReplicationStatus), default=ReplicationStatus.PENDING, nullable=False)  # type: ignore[assignment]
    current_iteration = Column(Integer, default=0, nullable=False)
    similarity_score = Column(Float, nullable=True)
    output_dir = Column(String, nullable=False)

    # 生成ファイルパス
    html_filename = Column(String, nullable=True)
    css_filename = Column(String, nullable=True)
    js_filename = Column(String, nullable=True)

    # エラー情報
    error_message = Column(String, nullable=True)

    # 警告情報（部分的成功時）
    warnings = Column(String, nullable=True)

    # 評価メトリクス（CFS・セクション別スコア・イテレーション履歴・コスト等のJSON文字列）
    metrics_json = Column(Text, nullable=True)

    # タイムスタンプ
    created_at = Column(DateTime, default=_utc_now, nullable=False)
    updated_at = Column(DateTime, default=_utc_now, onupdate=_utc_now, nullable=False)

    def __repr__(self):
        return f"<ReplicationJob(id={self.id}, folder={self.input_folder}, status={self.status})>"
