"""SQLAlchemy 2.0 models and transactional repository for PriceWatch."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    desc,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from pricewatch.models import ProductRecord, RejectRecord, RunMetrics


class Base(DeclarativeBase):
    """Declarative base for PriceWatch tables."""


class Site(Base):
    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    parser: Mapped[str] = mapped_column(String(100), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("site_id", "external_id", name="uq_site_external"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    category: Mapped[str] = mapped_column(String(200), default="General")
    image_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PriceHistory(Base):
    __tablename__ = "price_history"
    __table_args__ = (Index("ix_price_history_prod_ts", "product_id", "scraped_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="GBP", nullable=False)
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    scraped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    items_parsed: Mapped[int] = mapped_column(Integer, default=0)
    rejects: Mapped[int] = mapped_column(Integer, default=0)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    parse_rate: Mapped[float] = mapped_column(Float, default=1.0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Reject(Base):
    __tablename__ = "rejects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    raw_snippet: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertLog(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True)
    alert_type: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)


class Checkpoint(Base):
    __tablename__ = "checkpoints"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_name: Mapped[str] = mapped_column(String(100), nullable=False)
    state_json: Mapped[str] = mapped_column(Text, nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductMatch(Base):
    __tablename__ = "product_matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_a: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    product_b: Mapped[int] = mapped_column(ForeignKey("products.id"), nullable=False)
    similarity: Mapped[float] = mapped_column(Float, nullable=False)


class StorageRepository:
    """Transactional database repository supporting SQLite and PostgreSQL."""

    def __init__(self, database_url: str = "sqlite:///pricewatch.db") -> None:
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine = create_engine(database_url, future=True, connect_args=connect_args)
        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False)

    def create_tables(self) -> None:
        Base.metadata.create_all(self.engine)

    def ensure_site(self, name: str, base_url: str, parser: str, enabled: bool = True) -> Site:
        with self.SessionLocal() as session:
            site = session.scalar(select(Site).where(Site.name == name))
            if site is None:
                site = Site(name=name, base_url=base_url, parser=parser, enabled=enabled)
                session.add(site)
                session.commit()
                session.refresh(site)
            return site

    def start_run(self, run_id: str, site_id: int) -> None:
        with self.SessionLocal() as session:
            run = Run(
                id=run_id,
                site_id=site_id,
                started_at=datetime.now(UTC),
                status="running",
            )
            session.add(run)
            session.commit()

    def finish_run(self, metrics: RunMetrics) -> None:
        with self.SessionLocal() as session:
            run = session.get(Run, metrics.run_id)
            if run is not None:
                run.finished_at = datetime.now(UTC)
                run.status = metrics.status
                run.pages_fetched = metrics.pages_fetched
                run.items_parsed = metrics.items_parsed
                run.rejects = metrics.rejects
                run.retries = metrics.retries
                run.parse_rate = metrics.parse_rate
                run.error = metrics.error
                session.commit()

    def upsert_products_batch(
        self,
        site_id: int,
        run_id: str,
        records: list[ProductRecord],
        rejects: list[RejectRecord] | None = None,
    ) -> dict[str, Any]:
        """Atomically upsert products, append changed price history, and log rejects.

        Returns counts and price-change events for alerting.
        """
        now = datetime.now(UTC)
        new_history = 0
        events: list[dict[str, Any]] = []

        with self.SessionLocal.begin() as session:
            for rec in records:
                prod = session.scalar(
                    select(Product).where(
                        Product.site_id == site_id,
                        Product.external_id == rec.external_id,
                    )
                )
                if prod is None:
                    prod = Product(
                        site_id=site_id,
                        external_id=rec.external_id,
                        url=str(rec.url),
                        title=rec.title,
                        category=rec.category,
                        image_url=rec.image_url,
                        first_seen=now,
                        last_seen=now,
                    )
                    session.add(prod)
                    session.flush()
                else:
                    prod.url = str(rec.url)
                    prod.title = rec.title
                    prod.category = rec.category
                    prod.image_url = rec.image_url
                    prod.last_seen = now

                latest = session.scalar(
                    select(PriceHistory)
                    .where(PriceHistory.product_id == prod.id)
                    .order_by(desc(PriceHistory.scraped_at), desc(PriceHistory.id))
                    .limit(1)
                )

                changed = (
                    latest is None
                    or abs(latest.price - rec.price) > 1e-6
                    or latest.in_stock != rec.in_stock
                )
                if changed:
                    hist = PriceHistory(
                        product_id=prod.id,
                        price=rec.price,
                        currency=rec.currency,
                        in_stock=rec.in_stock,
                        rating=rec.rating,
                        scraped_at=now,
                        run_id=run_id,
                    )
                    session.add(hist)
                    new_history += 1

                    if latest is not None:
                        events.append(
                            {
                                "product_id": prod.id,
                                "title": prod.title,
                                "url": prod.url,
                                "old_price": latest.price,
                                "new_price": rec.price,
                                "was_in_stock": latest.in_stock,
                                "in_stock": rec.in_stock,
                            }
                        )

            for rej in rejects or []:
                session.add(
                    Reject(
                        run_id=run_id,
                        url=rej.url,
                        reason=rej.reason,
                        raw_snippet=rej.raw_snippet[:500],
                        created_at=now,
                    )
                )

        return {"upserted": len(records), "new_history": new_history, "events": events}

    def save_checkpoint(self, run_id: str, site_name: str, state: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        payload = json.dumps(state)
        with self.SessionLocal.begin() as session:
            cp = session.get(Checkpoint, run_id)
            if cp is None:
                cp = Checkpoint(run_id=run_id, site_name=site_name, state_json=payload, saved_at=now)
                session.add(cp)
            else:
                cp.state_json = payload
                cp.saved_at = now

    def load_checkpoint(self, run_id: str) -> dict[str, Any] | None:
        with self.SessionLocal() as session:
            cp = session.get(Checkpoint, run_id)
            if cp is None:
                return None
            return dict(json.loads(cp.state_json))

    def delete_checkpoint(self, run_id: str) -> None:
        with self.SessionLocal.begin() as session:
            cp = session.get(Checkpoint, run_id)
            if cp is not None:
                session.delete(cp)

    def recent_parse_rates(self, site_id: int, limit: int = 7) -> list[float]:
        with self.SessionLocal() as session:
            rows = session.scalars(
                select(Run.parse_rate)
                .where(Run.site_id == site_id, Run.status == "completed")
                .order_by(desc(Run.started_at))
                .limit(limit)
            ).all()
            return list(rows)

    def has_recent_alert(
        self, alert_type: str, product_id: int | None, window_hours: int = 24
    ) -> bool:
        cutoff = datetime.now(UTC) - timedelta(hours=window_hours)
        with self.SessionLocal() as session:
            stmt = select(AlertLog).where(
                AlertLog.alert_type == alert_type,
                AlertLog.sent_at >= cutoff,
            )
            if product_id is not None:
                stmt = stmt.where(AlertLog.product_id == product_id)
            return session.scalar(stmt.limit(1)) is not None

    def record_alert(
        self, alert_type: str, message: str, channel: str, product_id: int | None = None
    ) -> None:
        with self.SessionLocal.begin() as session:
            session.add(
                AlertLog(
                    product_id=product_id,
                    alert_type=alert_type,
                    message=message,
                    sent_at=datetime.now(UTC),
                    channel=channel,
                )
            )

    def list_products(
        self,
        limit: int = 50,
        offset: int = 0,
        search: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.SessionLocal() as session:
            stmt = select(Product)
            if search:
                stmt = stmt.where(Product.title.ilike(f"%{search}%"))
            if category:
                stmt = stmt.where(Product.category == category)
            stmt = stmt.order_by(Product.id).offset(offset).limit(limit)
            prods = session.scalars(stmt).all()
            out: list[dict[str, Any]] = []
            for p in prods:
                latest = self._latest_price(session, p.id)
                out.append(
                    {
                        "id": p.id,
                        "site_id": p.site_id,
                        "external_id": p.external_id,
                        "url": p.url,
                        "title": p.title,
                        "category": p.category,
                        "price": latest.price if latest else None,
                        "currency": latest.currency if latest else None,
                        "in_stock": latest.in_stock if latest else None,
                        "rating": latest.rating if latest else None,
                        "last_seen": p.last_seen.isoformat(),
                    }
                )
            return out

    @staticmethod
    def _latest_price(session: Session, product_id: int) -> PriceHistory | None:
        return session.scalar(
            select(PriceHistory)
            .where(PriceHistory.product_id == product_id)
            .order_by(desc(PriceHistory.scraped_at), desc(PriceHistory.id))
            .limit(1)
        )

    def get_product(self, product_id: int) -> dict[str, Any] | None:
        with self.SessionLocal() as session:
            p = session.get(Product, product_id)
            if p is None:
                return None
            latest = self._latest_price(session, p.id)
            return {
                "id": p.id,
                "site_id": p.site_id,
                "external_id": p.external_id,
                "url": p.url,
                "title": p.title,
                "category": p.category,
                "image_url": p.image_url,
                "price": latest.price if latest else None,
                "currency": latest.currency if latest else None,
                "in_stock": latest.in_stock if latest else None,
                "rating": latest.rating if latest else None,
                "first_seen": p.first_seen.isoformat(),
                "last_seen": p.last_seen.isoformat(),
            }

    def get_product_history(self, product_id: int) -> list[dict[str, Any]]:
        with self.SessionLocal() as session:
            rows = session.scalars(
                select(PriceHistory)
                .where(PriceHistory.product_id == product_id)
                .order_by(PriceHistory.scraped_at, PriceHistory.id)
            ).all()
            return [
                {
                    "id": h.id,
                    "price": h.price,
                    "currency": h.currency,
                    "in_stock": h.in_stock,
                    "rating": h.rating,
                    "scraped_at": h.scraped_at.isoformat(),
                    "run_id": h.run_id,
                }
                for h in rows
            ]

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.SessionLocal() as session:
            rows = session.scalars(
                select(Run).order_by(desc(Run.started_at)).limit(limit)
            ).all()
            return [
                {
                    "id": r.id,
                    "site_id": r.site_id,
                    "started_at": r.started_at.isoformat(),
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                    "status": r.status,
                    "pages_fetched": r.pages_fetched,
                    "items_parsed": r.items_parsed,
                    "rejects": r.rejects,
                    "retries": r.retries,
                    "parse_rate": r.parse_rate,
                    "error": r.error,
                }
                for r in rows
            ]

    def list_rejects(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.SessionLocal() as session:
            rows = session.scalars(
                select(Reject).order_by(desc(Reject.created_at)).limit(limit)
            ).all()
            return [
                {
                    "id": r.id,
                    "run_id": r.run_id,
                    "url": r.url,
                    "reason": r.reason,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]

    def save_matches(self, matches: list[tuple[int, int, float]]) -> None:
        with self.SessionLocal.begin() as session:
            session.query(ProductMatch).delete()
            for a, b, sim in matches:
                session.add(ProductMatch(product_a=a, product_b=b, similarity=sim))
