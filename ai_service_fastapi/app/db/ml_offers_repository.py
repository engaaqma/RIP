"""Repository protocol & Oracle implementation for Stage 6 AI Offers & Margin Settings."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from ai_service_fastapi.app.core.errors import AppError
from ai_service_fastapi.app.core.ids import uuid7
from ai_service_fastapi.app.db.oracle_client import OraclePoolManager
from ai_service_fastapi.app.schemas.ml_offers import (
    FeedbackType,
    MarginSettingsResponse,
    OfferEvidence,
    OfferStatus,
    SmartOfferItem,
)
from ai_service_fastapi.app.services.offers_engine import OfferCandidate


def _to_uuid(val: Any) -> UUID:
    if isinstance(val, UUID):
        return val
    if isinstance(val, bytes | bytearray | memoryview):
        return UUID(bytes=bytes(val))
    return UUID(str(val))


def _to_dt(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=UTC)
    return datetime.now(UTC)


class MLOffersRepository(Protocol):
    def get_margin_settings(self, session_id: UUID) -> MarginSettingsResponse: ...

    def update_margin_settings(
        self,
        session_id: UUID,
        *,
        restaurant_min_margin_pct: Decimal | None,
        product_overrides: dict[str, Decimal | None],
    ) -> MarginSettingsResponse: ...

    def save_offer_candidates(
        self,
        session_id: UUID,
        candidates: list[OfferCandidate],
    ) -> tuple[list[SmartOfferItem], int]: ...

    def list_offers(self, session_id: UUID) -> list[SmartOfferItem]: ...

    def update_offer_status(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        new_status: OfferStatus,
    ) -> SmartOfferItem: ...

    def record_offer_feedback(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        user_id: UUID,
        feedback: FeedbackType,
        notes: str | None,
    ) -> datetime: ...


class OracleMLOffersRepository:
    """Tenant-isolated Oracle persistence for ai_offers, offer_feedback, and min_margin_pct."""

    def __init__(self, pool: OraclePoolManager) -> None:
        self._pool = pool

    def get_margin_settings(self, session_id: UUID) -> MarginSettingsResponse:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            cur.execute("SELECT min_margin_pct FROM RIP_OWNER.v_restaurants_self")
            r_row = cur.fetchone()
            rest_margin = Decimal(str(r_row[0])) if r_row and r_row[0] is not None else None

            cur.execute(
                "SELECT canonical_name, min_margin_pct FROM RIP_OWNER.v_products "
                "WHERE min_margin_pct IS NOT NULL"
            )
            overrides = {str(row[0]): Decimal(str(row[1])) for row in cur.fetchall()}
            return MarginSettingsResponse(
                restaurant_min_margin_pct=rest_margin,
                product_overrides=overrides,
            )

    def update_margin_settings(
        self,
        session_id: UUID,
        *,
        restaurant_min_margin_pct: Decimal | None,
        product_overrides: dict[str, Decimal | None],
    ) -> MarginSettingsResponse:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            margin_val_f = (
                float(restaurant_min_margin_pct)
                if restaurant_min_margin_pct is not None
                else None
            )
            cur.execute(
                "UPDATE RIP_OWNER.v_restaurants_self "
                "SET min_margin_pct = :m, updated_at = SYSTIMESTAMP",
                {"m": margin_val_f},
            )
            for prod_name, margin_val in product_overrides.items():
                cur.execute(
                    "UPDATE RIP_OWNER.v_products "
                    "SET min_margin_pct = :m, updated_at = SYSTIMESTAMP "
                    "WHERE LOWER(canonical_name) = LOWER(:name)",
                    {
                        "m": float(margin_val) if margin_val is not None else None,
                        "name": prod_name,
                    },
                )
            conn.commit()
        return self.get_margin_settings(session_id)

    def save_offer_candidates(
        self,
        session_id: UUID,
        candidates: list[OfferCandidate],
    ) -> tuple[list[SmartOfferItem], int]:
        inserted: list[SmartOfferItem] = []
        skipped = 0
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            for c in candidates:
                cur.execute(
                    "SELECT COUNT(*) FROM RIP_OWNER.v_ai_offers WHERE dedup_key = :dk",
                    {"dk": c.dedup_key},
                )
                exists_row = cur.fetchone()
                if exists_row and int(exists_row[0]) > 0:
                    skipped += 1
                    continue

                offer_id = uuid7()
                rationale_str = json.dumps(
                    {
                        "summary_ar": c.rationale.summary_ar,
                        "summary_en": c.rationale.summary_en,
                        "metrics": c.rationale.metrics,
                        "period_start": c.rationale.period_start.isoformat(),
                        "period_end": c.rationale.period_end.isoformat(),
                        "margin_protection_note_ar": c.margin_protection_note_ar,
                        "margin_protection_note_en": c.margin_protection_note_en,
                    },
                    ensure_ascii=False,
                )
                cur.execute(
                    """
                    INSERT INTO RIP_OWNER.v_ai_offers (
                        id, restaurant_id, offer_type, dedup_key, title_ar, title_en,
                        rationale_json, confidence_score, min_impact, max_impact,
                        proposed_discount_pct, status, valid_from, valid_until, rule_version
                    ) VALUES (
                        :id, SYS_CONTEXT('RIP_CTX','RESTAURANT_ID'), :otype, :dk, :tar, :ten,
                        :rjson, :conf, :mini, :maxi, :disc, 'new', :vfrom, :vuntil, :rver
                    )
                    """,
                    {
                        "id": offer_id.bytes,
                        "otype": c.offer_type,
                        "dk": c.dedup_key,
                        "tar": c.title_ar,
                        "ten": c.title_en,
                        "rjson": rationale_str,
                        "conf": float(c.confidence_score),
                        "mini": float(c.min_impact) if c.min_impact is not None else None,
                        "maxi": float(c.max_impact) if c.max_impact is not None else None,
                        "disc": (
                            float(c.proposed_discount_pct)
                            if c.proposed_discount_pct is not None
                            else None
                        ),
                        "vfrom": c.valid_from,
                        "vuntil": c.valid_until,
                        "rver": c.rule_version,
                    },
                )
                inserted.append(
                    SmartOfferItem(
                        id=offer_id,
                        offer_type=c.offer_type,
                        dedup_key=c.dedup_key,
                        title_ar=c.title_ar,
                        title_en=c.title_en,
                        rationale=c.rationale,
                        confidence_score=c.confidence_score,
                        min_impact=c.min_impact,
                        max_impact=c.max_impact,
                        proposed_discount_pct=c.proposed_discount_pct,
                        margin_protection_note_ar=c.margin_protection_note_ar,
                        margin_protection_note_en=c.margin_protection_note_en,
                        status="new",
                        valid_from=c.valid_from,
                        valid_until=c.valid_until,
                        rule_version=c.rule_version,
                        feedback_score=0,
                        created_at=datetime.now(UTC),
                    )
                )
            conn.commit()
        return inserted, skipped

    def list_offers(self, session_id: UUID) -> list[SmartOfferItem]:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT o.id, o.offer_type, o.dedup_key, o.title_ar, o.title_en,
                       o.rationale_json, o.confidence_score, o.min_impact, o.max_impact,
                       o.proposed_discount_pct, o.status, o.valid_from, o.valid_until,
                       o.rule_version, o.created_at,
                       NVL((SELECT SUM(CASE WHEN f.feedback = 'helpful' THEN 1 ELSE -1 END)
                            FROM RIP_OWNER.v_offer_feedback f
                            WHERE f.ai_offer_id = o.id), 0) AS fb_score
                FROM RIP_OWNER.v_ai_offers o
                ORDER BY fb_score DESC, o.confidence_score DESC, o.created_at DESC
                """
            )
            items: list[SmartOfferItem] = []
            for row in cur.fetchall():
                raw_json = json.loads(row[5].read() if hasattr(row[5], "read") else str(row[5]))
                items.append(
                    SmartOfferItem(
                        id=_to_uuid(row[0]),
                        offer_type=row[1],
                        dedup_key=row[2],
                        title_ar=row[3],
                        title_en=row[4],
                        rationale=OfferEvidence(
                            summary_ar=raw_json["summary_ar"],
                            summary_en=raw_json["summary_en"],
                            metrics=raw_json.get("metrics", {}),
                            period_start=raw_json["period_start"],
                            period_end=raw_json["period_end"],
                        ),
                        confidence_score=Decimal(str(row[6])),
                        min_impact=Decimal(str(row[7])) if row[7] is not None else None,
                        max_impact=Decimal(str(row[8])) if row[8] is not None else None,
                        proposed_discount_pct=(
                            Decimal(str(row[9])) if row[9] is not None else None
                        ),
                        margin_protection_note_ar=raw_json.get("margin_protection_note_ar"),
                        margin_protection_note_en=raw_json.get("margin_protection_note_en"),
                        status=row[10],
                        valid_from=row[11].date() if hasattr(row[11], "date") else row[11],
                        valid_until=row[12].date() if hasattr(row[12], "date") else row[12],
                        rule_version=row[13],
                        feedback_score=int(row[15] or 0),
                        created_at=_to_dt(row[14]),
                    )
                )
            return items

    def update_offer_status(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        new_status: OfferStatus,
    ) -> SmartOfferItem:
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT status, valid_until FROM RIP_OWNER.v_ai_offers WHERE id = :id",
                {"id": offer_id.bytes},
            )
            row = cur.fetchone()
            if not row:
                raise AppError(
                    status_code=404,
                    code="OFFER_NOT_FOUND",
                    message_ar="العرض المطلوب غير موجود.",
                    message_en="Offer not found.",
                )
            cur_status = str(row[0])
            if cur_status in {"accepted", "rejected", "expired"}:
                raise AppError(
                    status_code=409,
                    code="INVALID_OFFER_TRANSITION",
                    message_ar="لا يمكن تغيير حالة عرض منتهي أو مقبول أو مرفوض.",
                    message_en=f"Cannot transition offer from terminal status '{cur_status}'.",
                )
            cur.execute(
                "UPDATE RIP_OWNER.v_ai_offers SET status = :st, updated_at = SYSTIMESTAMP "
                "WHERE id = :id",
                {"st": new_status, "id": offer_id.bytes},
            )
            conn.commit()
        for item in self.list_offers(session_id):
            if item.id == offer_id:
                return item
        raise AppError(
            status_code=404,
            code="OFFER_NOT_FOUND",
            message_ar="العرض المطلوب غير موجود.",
            message_en="Offer not found.",
        )

    def record_offer_feedback(
        self,
        session_id: UUID,
        *,
        offer_id: UUID,
        user_id: UUID,
        feedback: FeedbackType,
        notes: str | None,
    ) -> datetime:
        now = datetime.now(UTC)
        with self._pool.acquire_tenant_connection(session_id) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM RIP_OWNER.v_ai_offers WHERE id = :id",
                {"id": offer_id.bytes},
            )
            cnt_row = cur.fetchone()
            if not cnt_row or int(cnt_row[0]) == 0:
                raise AppError(
                    status_code=404,
                    code="OFFER_NOT_FOUND",
                    message_ar="العرض المطلوب غير موجود.",
                    message_en="Offer not found.",
                )
            cur.execute(
                """
                MERGE INTO RIP_OWNER.v_offer_feedback dst
                USING (SELECT :oid AS ai_offer_id, :uid AS user_id FROM dual) src
                ON (dst.ai_offer_id = src.ai_offer_id AND dst.user_id = src.user_id)
                WHEN MATCHED THEN
                    UPDATE SET dst.feedback = :fb, dst.notes = :notes, dst.updated_at = SYSTIMESTAMP
                WHEN NOT MATCHED THEN
                    INSERT (id, restaurant_id, ai_offer_id, user_id, feedback, notes)
                    VALUES (:fid, SYS_CONTEXT('RIP_CTX','RESTAURANT_ID'), :oid, :uid, :fb, :notes)
                """,
                {
                    "fid": uuid7().bytes,
                    "oid": offer_id.bytes,
                    "uid": user_id.bytes,
                    "fb": feedback,
                    "notes": notes,
                },
            )
            conn.commit()
        return now
