"""Customer-supplied material (来料加工) ownership & equity domain.

This module is deliberately *separate* from the self-owned stock in
``models.Bar``.  Customer supplied bars must never be silently merged into the
processing centre's own inventory with only a name on an order:

* ``Customer``            — the material owner (may own a login account).
* ``MaterialReceipt``     — an inbound delivery note (收货单), scanned once.
* ``CustomerMaterial``    — a physical supplied bar / cut segment (实际物料).
* ``SubstitutionAuthorization`` — explicit opt-in to common-pool substitution.
* ``InboundServiceOrder`` — the processing service ordered by a customer.
* ``MaterialProcessing``  — one real cut / consumption + the equity carry-post.
* ``EquityEntry``         — append-only mm equity ledger (可用权益流水).
* ``MaterialReturn`` / ``ReturnAllocation`` — concrete return orders.
* ``CompensationCase``    — loss / downgrade cases against affected equity.

We implement the **equity-ledger model** (流水模型): equity is measured in
millimetres per (customer, material, grade) pool and is not bound to one physical
bar.  At return time a *fresh, concrete* set of deliverable materials is
allocated and approved; the new saw kerf is deducted from the recipient's
equity only when the segment is really cut / handed over.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

# ---------------------------------------------------------------------- enums as constants

# Receipt lifecycle
RECEIPT_DRAFT = "registered"          # 已扫码登记，待客户确认实测/等级/数量
RECEIPT_CONFIRMED = "confirmed"        # 客户已确认，权益已入账、实物在库
RECEIPT_DISPUTED = "disputed"          # 客户对实测/等级/数量有异议
RECEIPT_CANCELLED = "cancelled"

# Physical supplied material lifecycle (separate from own-stock BarStatus)
MAT_PENDING = "pending"               # 收货登记，尚未经客户确认入账
MAT_IN_STOCK = "in_stock"             # 确认后在库（整根或有余段）
MAT_PARTIAL = "partial"               # 已开切，仍有剩余
MAT_CONSUMED = "consumed"             # 全部切完
MAT_RETURNED = "returned"             # 已整根/整段交还客户
MAT_DELIVERED = "delivered"           # 退料裁出段已交付
MAT_LOST = "lost"                     # 丢失
MAT_SCRAPPED = "scrapped"             # 报废
MAT_DOWNGRADED = "downgraded"         # 等级降级（仍在库，grade 已改）

ON_HAND_STATUSES = (MAT_IN_STOCK, MAT_PARTIAL, MAT_DOWNGRADED)

CUSTODY_ISOLATED = "isolated"          # 逐根隔离：只供本客户订单使用
CUSTODY_POOL = "pool"                  # 已获双向授权，进入共同加工池

# Substitution authorization
AUTH_PENDING = "pending"              # 员工已建邀请，待客户本人同意
AUTH_ACTIVE = "active"
AUTH_REVOKED = "revoked"

# Service order
SO_OPEN = "open"
SO_IN_PROCESS = "in_process"
SO_COMPLETED = "completed"
SO_CANCELLED = "cancelled"

# Equity entry types
EQ_RECEIPT = "receipt"                       # 收货确认 +
EQ_CONSUME = "consume"                       # 物理消耗（记在供料权属人） -
EQ_SUB_OUT = "substitution_transfer_out"     # 代用消耗 / 权益转出（下单客户） -
EQ_SUB_IN = "substitution_transfer_in"       # 代用权益转入（供料客户） +
EQ_RETURN = "return_deliver"                 # 退料净段交付 -
EQ_RETURN_KERF = "return_kerf"               # 退料裁取新增锯缝 -
EQ_COMP_IN = "compensation_in"               # 额外补偿长度 +
EQ_WRITEOFF = "compensation_writeoff"        # 现金理赔后权益核销 -
EQ_GRADE_OUT = "grade_transfer_out"          # 降级：权益从原等级池转出 -
EQ_GRADE_IN = "grade_transfer_in"            # 降级：权益转入新等级池 +
EQ_ADJUST = "adjust"                         # 实测修正 / 调整 ±

# Return order lifecycle
RET_DRAFT = "draft"                    # 申请/编制分配中，不冻结
RET_APPROVED = "approved"             # 具体退料单已最终批准，实物与权益冻结
RET_DELIVERED = "delivered"           # 已真实裁切/交还，权益已扣
RET_NEGOTIATION = "negotiation"       # 无法分出合格实物，转待协商
RET_CANCELLED = "cancelled"

ALLOC_PLANNED = "planned"
ALLOC_LOCKED = "locked"
ALLOC_DELIVERED = "delivered"
ALLOC_CANCELLED = "cancelled"

# Compensation
COMP_OPEN = "open"
COMP_ASSESSED = "assessed"
COMP_APPROVED = "approved"
COMP_DONE = "compensated"
COMP_REJECTED = "rejected"

INCIDENT_LOST = "lost"
INCIDENT_DEGRADED = "degraded"
INCIDENT_DEFECT = "hidden_defect"


class Customer(Base):
    """A customer who owns supplied material and holds mm equity."""

    __tablename__ = "inbound_customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    contact: Mapped[str] = mapped_column(String(80), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MaterialReceipt(Base):
    """来料收货单. Duplicate scans return the same receipt, never new equity."""

    __tablename__ = "inbound_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    scan_code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=RECEIPT_DRAFT, index=True)
    material: Mapped[str] = mapped_column(String(40), default="Q235方钢")
    grade: Mapped[str] = mapped_column(String(4), default="A")
    # Projects this inbound material is allowed to serve (核对允许的项目).
    allowed_project_codes: Mapped[list] = mapped_column(JSON, default=list)
    carrier: Mapped[str] = mapped_column(String(80), default="")
    delivery_note_no: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    scan_count: Mapped[int] = mapped_column(Integer, default=1)
    first_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmation_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    customer: Mapped[Customer] = relationship(lazy="selectin")
    items: Mapped[list[CustomerMaterial]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan", lazy="selectin"
    )


class CustomerMaterial(Base):
    """One physical supplied bar or a segment cut out for a return.

    ``remaining_length_mm`` is the physical truth and moves only on a real
    processing cut / real return cut.  ``reserved_mm`` is an encumbrance placed
    when a *concrete* return order is finally approved (so the same mm cannot be
    promised twice); it is released/converted at real delivery.
    """

    __tablename__ = "inbound_materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    tag: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    receipt_id: Mapped[int | None] = mapped_column(
        ForeignKey("inbound_receipts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    # Current owner-of-record / provenance of the physical bar. In the pool the
    # equity ledger (not this field) determines who may claim material.
    owner_customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    material: Mapped[str] = mapped_column(String(40), index=True)
    grade: Mapped[str] = mapped_column(String(4), index=True)
    nominal_length_mm: Mapped[int] = mapped_column(Integer)
    measured_length_mm: Mapped[int] = mapped_column(Integer)
    original_length_mm: Mapped[int] = mapped_column(Integer)
    remaining_length_mm: Mapped[int] = mapped_column(Integer)
    reserved_mm: Mapped[int] = mapped_column(Integer, default=0)
    # Absolute head cursor for the next cut (saw advances head-first).
    cursor_mm: Mapped[int] = mapped_column(Integer, default=0)
    kerf_mm: Mapped[int] = mapped_column(Integer, default=5)
    defect_zones: Mapped[list] = mapped_column(JSON, default=list)
    custody_mode: Mapped[str] = mapped_column(String(12), default=CUSTODY_ISOLATED, index=True)
    pooled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default=MAT_PENDING, index=True)
    location: Mapped[str] = mapped_column(String(80), default="来料区")
    kind: Mapped[str] = mapped_column(String(20), default="bar")  # bar | return_segment
    parent_material_id: Mapped[int | None] = mapped_column(
        ForeignKey("inbound_materials.id"), nullable=True, index=True
    )
    return_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("material_returns.id", ondelete="SET NULL"), nullable=True, index=True
    )
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    receipt: Mapped[MaterialReceipt | None] = relationship(back_populates="items", lazy="selectin")

    __table_args__ = (Index("ix_inmat_pool_grade", "pooled", "material", "grade"),)


class SubstitutionAuthorization(Base):
    """Explicit customer consent to equal-grade / scoped substitution & pooling.

    A cross-customer cut requires an *active* authorization on BOTH sides at the
    moment of cutting.  Staff can create a ``pending`` invitation but only the
    customer's own login can move it to ``active`` — the implementation never
    consents to mixing on a customer's behalf.
    """

    __tablename__ = "substitution_authorizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    # NULL counterparty => open common pool with every mutually-consented member
    # of the same material/grade.  Otherwise a named bilateral permission.
    counterparty_id: Mapped[int | None] = mapped_column(
        ForeignKey("inbound_customers.id"), nullable=True, index=True
    )
    material: Mapped[str] = mapped_column(String(40))
    grade: Mapped[str] = mapped_column(String(4))
    same_grade_only: Mapped[bool] = mapped_column(Boolean, default=True)
    # Grades this customer accepts as substitute supply (empty => only ``grade``).
    allowed_grades: Mapped[list] = mapped_column(JSON, default=list)
    equal_quantity_only: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_common_pool: Mapped[bool] = mapped_column(Boolean, default=True)
    # Project whitelist; empty => all projects for this customer.
    project_codes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default=AUTH_PENDING, index=True)
    consent_text: Mapped[str] = mapped_column(Text, default="")
    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consented_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoke_reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    customer: Mapped[Customer] = relationship(lazy="selectin", foreign_keys=[customer_id])


class InboundServiceOrder(Base):
    """A processing service order kept separate from material ownership."""

    __tablename__ = "inbound_service_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    project_code: Mapped[str] = mapped_column(String(60), index=True)
    project_name: Mapped[str] = mapped_column(String(120), default="")
    material: Mapped[str] = mapped_column(String(40))
    grade: Mapped[str] = mapped_column(String(4))
    allowed_grade_substitutes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default=SO_OPEN, index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    customer: Mapped[Customer] = relationship(lazy="selectin")
    items: Mapped[list[InboundServiceItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )


class InboundServiceItem(Base):
    __tablename__ = "inbound_service_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("inbound_service_orders.id", ondelete="CASCADE"), index=True
    )
    length_mm: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    produced_count: Mapped[int] = mapped_column(Integer, default=0)

    order: Mapped[InboundServiceOrder] = relationship(back_populates="items", lazy="selectin")


class MaterialProcessing(Base):
    """One real cut from a supplied bar against a service order.

    Also carries the provenance that lets a customer see a delivered piece was
    lawfully made from someone else's authorized bar.
    """

    __tablename__ = "inbound_processings"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    service_order_id: Mapped[int] = mapped_column(ForeignKey("inbound_service_orders.id"), index=True)
    service_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("inbound_service_items.id"), nullable=True
    )
    # Customer who owns the service order / receives the piece / bears kerf.
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("inbound_materials.id"), index=True)
    # Owner-of-record of the source bar (supplier of the physical mm).
    material_owner_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    output_length_mm: Mapped[int] = mapped_column(Integer)
    kerf_mm: Mapped[int] = mapped_column(Integer)
    gross_mm: Mapped[int] = mapped_column(Integer)
    start_mm: Mapped[int] = mapped_column(Integer)
    end_mm: Mapped[int] = mapped_column(Integer)
    is_substitution: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    authorization_id: Mapped[int | None] = mapped_column(
        ForeignKey("substitution_authorizations.id"), nullable=True
    )
    counter_authorization_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    settlement_group: Mapped[str] = mapped_column(String(60), index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    executed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    material: Mapped[CustomerMaterial] = relationship(lazy="selectin")
    order: Mapped[InboundServiceOrder] = relationship(lazy="selectin")


class EquityEntry(Base):
    """Append-only mm equity ledger. Balance per pool = sum(delta_mm)."""

    __tablename__ = "equity_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    material: Mapped[str] = mapped_column(String(40), index=True)
    grade: Mapped[str] = mapped_column(String(4), index=True)
    delta_mm: Mapped[int] = mapped_column(Integer)
    balance_after_mm: Mapped[int] = mapped_column(Integer)
    entry_type: Mapped[str] = mapped_column(String(32), index=True)
    settlement_group: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    counterparty_id: Mapped[int | None] = mapped_column(ForeignKey("inbound_customers.id"), nullable=True)
    receipt_id: Mapped[int | None] = mapped_column(ForeignKey("inbound_receipts.id"), nullable=True)
    processing_id: Mapped[int | None] = mapped_column(ForeignKey("inbound_processings.id"), nullable=True)
    return_id: Mapped[int | None] = mapped_column(ForeignKey("material_returns.id"), nullable=True)
    compensation_id: Mapped[int | None] = mapped_column(ForeignKey("compensation_cases.id"), nullable=True)
    memo: Mapped[str] = mapped_column(Text, default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    customer: Mapped[Customer] = relationship(lazy="selectin", foreign_keys=[customer_id])

    __table_args__ = (
        Index("ix_equity_pool", "customer_id", "material", "grade", "id"),
        UniqueConstraint("idempotency_key", name="uq_equity_idem"),
    )


class MaterialReturn(Base):
    """A concrete, approvable return order (退料单).

    An approved order encumbers equity (via ``status == approved`` cost) and
    reserves physical mm; nothing is shown as *returned* until it is really
    delivered and the equity kerf/length entries are posted.
    """

    __tablename__ = "material_returns"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    material: Mapped[str] = mapped_column(String(40))
    grade: Mapped[str] = mapped_column(String(4))
    requested_mm: Mapped[int] = mapped_column(Integer, default=0)
    return_kind: Mapped[str] = mapped_column(String(16), default="cut_segment")  # cut_segment|whole_bar
    status: Mapped[str] = mapped_column(String(16), default=RET_DRAFT, index=True)
    deliver_length_mm: Mapped[int] = mapped_column(Integer, default=0)
    kerf_total_mm: Mapped[int] = mapped_column(Integer, default=0)
    equity_cost_mm: Mapped[int] = mapped_column(Integer, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    negotiation_reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_by_customer: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    customer: Mapped[Customer] = relationship(lazy="selectin")
    allocations: Mapped[list[ReturnAllocation]] = relationship(
        back_populates="return_order", cascade="all, delete-orphan", lazy="selectin"
    )


class ReturnAllocation(Base):
    """A concrete deliverable: a whole material or a segment cut from one."""

    __tablename__ = "return_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(
        ForeignKey("material_returns.id", ondelete="CASCADE"), index=True
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("inbound_materials.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="segment")  # whole|segment
    length_mm: Mapped[int] = mapped_column(Integer)
    kerf_mm: Mapped[int] = mapped_column(Integer, default=0)
    equity_cost_mm: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default=ALLOC_PLANNED, index=True)
    produced_material_id: Mapped[int | None] = mapped_column(
        ForeignKey("inbound_materials.id"), nullable=True
    )
    note: Mapped[str] = mapped_column(Text, default="")

    return_order: Mapped[MaterialReturn] = relationship(back_populates="allocations", lazy="selectin")
    material: Mapped[CustomerMaterial] = relationship(lazy="selectin", foreign_keys=[material_id])


class CompensationCase(Base):
    """Loss / downgrade / hidden-defect case filed against affected equity."""

    __tablename__ = "compensation_cases"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("inbound_customers.id"), index=True)
    material_id: Mapped[int | None] = mapped_column(ForeignKey("inbound_materials.id"), nullable=True)
    receipt_id: Mapped[int | None] = mapped_column(ForeignKey("inbound_receipts.id"), nullable=True)
    incident_type: Mapped[str] = mapped_column(String(16), default=INCIDENT_LOST)
    status: Mapped[str] = mapped_column(String(16), default=COMP_OPEN, index=True)
    material_ref: Mapped[str] = mapped_column(String(60), default="")
    material: Mapped[str] = mapped_column(String(40), default="Q235方钢")
    grade: Mapped[str] = mapped_column(String(4), default="A")
    grade_to: Mapped[str | None] = mapped_column(String(4), nullable=True)
    affected_equity_mm: Mapped[int] = mapped_column(Integer, default=0)
    resolution_type: Mapped[str] = mapped_column(String(20), default="")  # replace_material|cash_settle
    compensate_mm: Mapped[int] = mapped_column(Integer, default=0)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str] = mapped_column(Text, default="")
    resolution_note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    customer: Mapped[Customer] = relationship(lazy="selectin")
