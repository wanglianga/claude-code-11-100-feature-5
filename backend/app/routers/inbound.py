from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..deps import current_user, require_roles, role_value
from ..db import get_db
from ..inbound_models import (
    AUTH_ACTIVE,
    Customer,
    CustomerMaterial,
    CompensationCase,
    EquityEntry,
    InboundServiceOrder,
    MaterialProcessing,
    MaterialReceipt,
    MaterialReturn,
    ReturnAllocation,
    SubstitutionAuthorization,
)
from ..models import User
from ..services import inbound as svc
from ..services.common import DomainError

router = APIRouter(prefix="/api")


def _conflict(exc: DomainError) -> HTTPException:
    return HTTPException(status_code=409, detail={"message": exc.message, "code": exc.code, **exc.extra})


def _iso(dt):
    return dt.isoformat() if dt else None


# --------------------------------------------------------------------- serializers


def customer_brief(c: Customer) -> dict:
    return {"id": c.id, "code": c.code, "name": c.name, "contact": c.contact,
            "phone": c.phone, "user_id": c.user_id}


def material_dict(m: CustomerMaterial) -> dict:
    return {
        "id": m.id, "tag": m.tag, "receipt_id": m.receipt_id,
        "customer_id": m.customer_id, "owner_customer_id": m.owner_customer_id,
        "material": m.material, "grade": m.grade,
        "nominal_length_mm": m.nominal_length_mm, "measured_length_mm": m.measured_length_mm,
        "original_length_mm": m.original_length_mm,
        "remaining_length_mm": m.remaining_length_mm, "reserved_mm": m.reserved_mm,
        "promiseable_mm": m.remaining_length_mm - m.reserved_mm,
        "cursor_mm": m.cursor_mm, "kerf_mm": m.kerf_mm,
        "defect_zones": m.defect_zones, "custody_mode": m.custody_mode, "pooled": m.pooled,
        "status": m.status, "location": m.location, "kind": m.kind,
        "parent_material_id": m.parent_material_id, "return_order_id": m.return_order_id,
        "note": m.note,
    }


def receipt_dict(r: MaterialReceipt) -> dict:
    return {
        "id": r.id, "code": r.code, "scan_code": r.scan_code, "customer_id": r.customer_id,
        "customer": customer_brief(r.customer) if r.customer else None,
        "status": r.status, "material": r.material, "grade": r.grade,
        "allowed_project_codes": r.allowed_project_codes,
        "carrier": r.carrier, "delivery_note_no": r.delivery_note_no, "note": r.note,
        "scan_count": r.scan_count,
        "confirmed_at": _iso(r.confirmed_at), "confirmation_snapshot": r.confirmation_snapshot,
        "created_at": _iso(r.created_at),
        "items": [material_dict(m) for m in r.items],
    }


def auth_dict(a: SubstitutionAuthorization, customers: dict[int, Customer] | None = None) -> dict:
    cp = None
    if a.counterparty_id and customers:
        c = customers.get(a.counterparty_id)
        cp = customer_brief(c) if c else {"id": a.counterparty_id}
    return {
        "id": a.id, "code": a.code, "customer_id": a.customer_id,
        "customer": customer_brief(a.customer) if a.customer else None,
        "counterparty_id": a.counterparty_id, "counterparty": cp,
        "material": a.material, "grade": a.grade, "same_grade_only": a.same_grade_only,
        "allowed_grades": a.allowed_grades, "equal_quantity_only": a.equal_quantity_only,
        "allow_common_pool": a.allow_common_pool, "project_codes": a.project_codes,
        "status": a.status, "consent_text": a.consent_text,
        "consented_at": _iso(a.consented_at), "revoked_at": _iso(a.revoked_at),
        "revoke_reason": a.revoke_reason, "created_at": _iso(a.created_at),
    }


def entry_dict(e: EquityEntry) -> dict:
    return {
        "id": e.id, "customer_id": e.customer_id,
        "customer_name": e.customer.name if e.customer else None,
        "material": e.material, "grade": e.grade, "delta_mm": e.delta_mm,
        "balance_after_mm": e.balance_after_mm, "entry_type": e.entry_type,
        "settlement_group": e.settlement_group, "counterparty_id": e.counterparty_id,
        "receipt_id": e.receipt_id, "processing_id": e.processing_id,
        "return_id": e.return_id, "compensation_id": e.compensation_id,
        "memo": e.memo, "created_at": _iso(e.created_at),
    }


def allocation_dict(a: ReturnAllocation) -> dict:
    return {
        "id": a.id, "material_id": a.material_id,
        "material_tag": a.material.tag if a.material else None,
        "kind": a.kind, "length_mm": a.length_mm, "kerf_mm": a.kerf_mm,
        "equity_cost_mm": a.equity_cost_mm, "status": a.status,
        "produced_material_id": a.produced_material_id, "note": a.note,
    }


def return_dict(r: MaterialReturn) -> dict:
    delivered_mm = sum(a.length_mm for a in r.allocations if a.status == "delivered") if r.status == "delivered" else 0
    return {
        "id": r.id, "code": r.code, "customer_id": r.customer_id,
        "customer": customer_brief(r.customer) if r.customer else None,
        "material": r.material, "grade": r.grade, "requested_mm": r.requested_mm,
        "return_kind": r.return_kind, "status": r.status,
        "deliver_length_mm": r.deliver_length_mm, "kerf_total_mm": r.kerf_total_mm,
        "equity_cost_mm": r.equity_cost_mm,
        # The ONLY truthful "already handed back" number: delivered orders only.
        "returned_net_mm": delivered_mm if r.status == "delivered" else 0,
        "returned_kerf_mm": r.kerf_total_mm if r.status == "delivered" else 0,
        "reason": r.reason, "negotiation_reason": r.negotiation_reason,
        "approved_at": _iso(r.approved_at), "delivered_at": _iso(r.delivered_at),
        "received_by_customer": r.received_by_customer,
        "created_at": _iso(r.created_at),
        "allocations": [allocation_dict(a) for a in r.allocations],
    }


def case_dict(c: CompensationCase) -> dict:
    return {
        "id": c.id, "code": c.code, "customer_id": c.customer_id,
        "customer": customer_brief(c.customer) if c.customer else None,
        "material_id": c.material_id, "receipt_id": c.receipt_id,
        "incident_type": c.incident_type, "status": c.status, "material_ref": c.material_ref,
        "material": c.material, "grade": c.grade, "grade_to": c.grade_to,
        "affected_equity_mm": c.affected_equity_mm, "resolution_type": c.resolution_type,
        "compensate_mm": c.compensate_mm, "amount_cents": c.amount_cents,
        "description": c.description, "resolution_note": c.resolution_note,
        "created_at": _iso(c.created_at), "resolved_at": _iso(c.resolved_at),
    }


def processing_dict(p: MaterialProcessing, customers: dict[int, Customer]) -> dict:
    return {
        "id": p.id, "code": p.code, "service_order_id": p.service_order_id,
        "order_code": p.order.code if p.order else None,
        "project_code": p.order.project_code if p.order else None,
        "customer_id": p.customer_id,
        "customer_name": customers.get(p.customer_id).name if customers.get(p.customer_id) else None,
        "material_id": p.material_id,
        "material_tag": p.material.tag if p.material else None,
        "material_owner_id": p.material_owner_id,
        "material_owner_name": customers.get(p.material_owner_id).name if customers.get(p.material_owner_id) else None,
        "output_length_mm": p.output_length_mm, "kerf_mm": p.kerf_mm, "gross_mm": p.gross_mm,
        "start_mm": p.start_mm, "end_mm": p.end_mm,
        "is_substitution": p.is_substitution,
        "authorization_id": p.authorization_id,
        "settlement_group": p.settlement_group, "note": p.note,
        "executed_at": _iso(p.executed_at),
    }


async def _customer_pools(db: AsyncSession, customer_id: int) -> list[dict]:
    entries = (await db.scalars(select(EquityEntry).where(EquityEntry.customer_id == customer_id))).all()
    agg: dict[tuple, int] = {}
    for e in entries:
        agg[(e.material, e.grade)] = agg.get((e.material, e.grade), 0) + e.delta_mm
    out = []
    for (material, grade), bal in agg.items():
        held = await svc.held_for_returns(db, customer_id, material, grade)
        out.append({"material": material, "grade": grade, "balance_mm": bal,
                    "held_return_mm": held, "available_mm": bal - held})
    return out


async def current_customer(
    user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
) -> Customer:
    if role_value(user.role) != "customer":
        raise HTTPException(403, "该接口仅来料客户账号可访问")
    c = await svc.get_customer_by_user(db, user)
    if c is None:
        raise HTTPException(403, "当前账号未关联客户档案")
    return c


# =================================================================== staff endpoints


class CustomerIn(BaseModel):
    code: str | None = None
    name: str
    contact: str = ""
    phone: str = ""
    note: str = ""
    username: str | None = None
    password: str | None = None


@router.post("/inbound/customers")
async def create_customer(body: CustomerIn, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_roles("planner"))):
    try:
        c = await svc.create_customer(db, code=body.code, name=body.name, actor=user,
                                      contact=body.contact, phone=body.phone, note=body.note,
                                      username=body.username, password=body.password)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return customer_brief(c)


@router.get("/inbound/customers")
async def list_customers(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    cs = (await db.scalars(select(Customer).order_by(Customer.id))).all()
    out = []
    for c in cs:
        pools = await _customer_pools(db, c.id)
        out.append({**customer_brief(c), "pools": pools,
                    "total_available_mm": sum(p["available_mm"] for p in pools)})
    return {"customers": out}


@router.get("/inbound/customers/{customer_id}")
async def get_customer(customer_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(current_user)):
    c = await db.get(Customer, customer_id)
    if c is None:
        raise HTTPException(404, "客户不存在")
    pools = await _customer_pools(db, c.id)
    entries = (await db.scalars(
        select(EquityEntry).where(EquityEntry.customer_id == customer_id).order_by(EquityEntry.id)
    )).all()
    return {**customer_brief(c), "pools": pools,
            "entries": [entry_dict(e) for e in entries]}


class ReceiptItemIn(BaseModel):
    tag: str | None = None
    measured_length_mm: int = Field(gt=0)
    nominal_length_mm: int | None = None
    grade: str | None = None
    material: str | None = None
    location: str | None = None
    defect_zones: list[dict] = []
    note: str = ""


class ReceiptIn(BaseModel):
    customer_id: int
    material: str = "Q235方钢"
    grade: str = "A"
    items: list[ReceiptItemIn]
    allowed_project_codes: list[str] = []
    code: str | None = None
    scan_code: str | None = None
    carrier: str = ""
    delivery_note_no: str = ""
    note: str = ""


@router.post("/inbound/receipts")
async def create_receipt(body: ReceiptIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_roles("planner", "picker"))):
    try:
        rc, duplicate = await svc.create_receipt(
            db, customer_id=body.customer_id, actor=user, material=body.material, grade=body.grade,
            items=[i.model_dump() for i in body.items],
            allowed_project_codes=body.allowed_project_codes, code=body.code,
            scan_code=body.scan_code, carrier=body.carrier,
            delivery_note_no=body.delivery_note_no, note=body.note)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(rc)
    return {"duplicate": duplicate, "receipt": receipt_dict(rc)}


@router.get("/inbound/receipts")
async def list_receipts(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    rcs = (await db.scalars(select(MaterialReceipt).order_by(MaterialReceipt.id.desc()))).all()
    return {"receipts": [receipt_dict(r) for r in rcs]}


@router.get("/inbound/receipts/{receipt_id}")
async def get_receipt(receipt_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(current_user)):
    r = await db.get(MaterialReceipt, receipt_id)
    if r is None:
        raise HTTPException(404, "收货单不存在")
    return receipt_dict(r)


class ScanIn(BaseModel):
    scan_code: str


@router.post("/inbound/receipts/scan")
async def scan_receipt(body: ScanIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_roles("planner", "picker"))):
    try:
        res = await svc.scan_code(db, body.scan_code)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return res


class ConfirmIn(BaseModel):
    accept: bool = True
    measured_overrides: dict | None = None


@router.post("/inbound/receipts/{receipt_id}/confirm")
async def confirm_receipt(receipt_id: int, body: ConfirmIn | None = None,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_roles("planner", "picker"))):
    body = body or ConfirmIn()
    try:
        rc, duplicate = await svc.confirm_receipt(
            db, receipt_id, user, accept=body.accept, measured_overrides=body.measured_overrides)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(rc)
    return {"duplicate": duplicate, "receipt": receipt_dict(rc)}


@router.get("/inbound/materials")
async def list_materials(status: str | None = None, pooled: bool | None = None,
                         customer_id: int | None = None,
                         db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    q = select(CustomerMaterial).order_by(CustomerMaterial.id.desc())
    if status:
        q = q.where(CustomerMaterial.status == status)
    if pooled is not None:
        q = q.where(CustomerMaterial.pooled.is_(pooled))
    if customer_id is not None:
        q = q.where(CustomerMaterial.customer_id == customer_id)
    mats = (await db.scalars(q)).all()
    return {"materials": [material_dict(m) for m in mats]}


@router.get("/inbound/materials/{material_id}")
async def get_material(material_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(current_user)):
    m = await db.get(CustomerMaterial, material_id)
    if m is None:
        raise HTTPException(404, "来料实物不存在")
    procs = (await db.scalars(
        select(MaterialProcessing).where(MaterialProcessing.material_id == material_id)
        .order_by(MaterialProcessing.id))).all()
    customers = {c.id: c for c in (await db.scalars(select(Customer))).all()}
    return {**material_dict(m),
            "processings": [processing_dict(p, customers) for p in procs]}


class PoolIn(BaseModel):
    pooled: bool


@router.post("/inbound/materials/{material_id}/pool")
async def pool_material(material_id: int, body: PoolIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_roles("planner"))):
    try:
        m = await svc.set_material_pooled(db, material_id, body.pooled, user)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return material_dict(m)


class DefectIn(BaseModel):
    zones: list[dict]
    note: str = ""


@router.post("/inbound/materials/{material_id}/defects")
async def add_defect(material_id: int, body: DefectIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_roles("planner", "inspector"))):
    try:
        m = await svc.add_material_defect(db, material_id, body.zones, user, body.note)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return material_dict(m)


# --------------------------------------------------------------------- auth staff


class AuthIn(BaseModel):
    customer_id: int
    counterparty_id: int | None = None
    material: str = "Q235方钢"
    grade: str = "A"
    same_grade_only: bool = True
    allowed_grades: list[str] = []
    equal_quantity_only: bool = True
    allow_common_pool: bool = True
    project_codes: list[str] = []
    consent_text: str = ""
    pool_existing: bool = False


@router.get("/inbound/authorizations")
async def list_auths(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    auths = (await db.scalars(select(SubstitutionAuthorization).order_by(SubstitutionAuthorization.id.desc()))).all()
    customers = {c.id: c for c in (await db.scalars(select(Customer))).all()}
    return {"authorizations": [auth_dict(a, customers) for a in auths]}


@router.post("/inbound/authorizations")
async def create_auth_invite(body: AuthIn, db: AsyncSession = Depends(get_db),
                             user: User = Depends(require_roles("planner"))):
    # Staff may only create a PENDING invitation. Only the customer's own
    # /my/authorizations/consent can activate mixing consent.
    try:
        a = await svc.create_authorization(
            db, customer_id=body.customer_id, actor=user, active=False,
            counterparty_id=body.counterparty_id, material=body.material, grade=body.grade,
            same_grade_only=body.same_grade_only, allowed_grades=body.allowed_grades,
            equal_quantity_only=body.equal_quantity_only, allow_common_pool=body.allow_common_pool,
            project_codes=body.project_codes, consent_text=body.consent_text)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(a)
    return auth_dict(a)


class RevokeIn(BaseModel):
    reason: str = ""


@router.post("/inbound/authorizations/{auth_id}/revoke")
async def revoke_auth_staff(auth_id: int, body: RevokeIn | None = None,
                            db: AsyncSession = Depends(get_db),
                            user: User = Depends(require_roles("planner"))):
    body = body or RevokeIn()
    try:
        a = await svc.revoke_authorization(db, auth_id, user, body.reason)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(a)
    return auth_dict(a)


# -------------------------------------------------------------------- service orders


class OrderItemIn(BaseModel):
    length_mm: int = Field(gt=0)
    quantity: int = Field(default=1, gt=0)


class OrderIn(BaseModel):
    customer_id: int
    project_code: str
    project_name: str = ""
    material: str = "Q235方钢"
    grade: str = "A"
    allowed_grade_substitutes: list[str] = []
    items: list[OrderItemIn]
    note: str = ""


@router.post("/inbound/service-orders")
async def create_order(body: OrderIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_roles("planner"))):
    try:
        so = await svc.create_service_order(
            db, customer_id=body.customer_id, actor=user, project_code=body.project_code,
            project_name=body.project_name, material=body.material, grade=body.grade,
            allowed_grade_substitutes=body.allowed_grade_substitutes,
            items=[i.model_dump() for i in body.items], note=body.note)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return {"id": so.id, "code": so.code}


@router.get("/inbound/service-orders")
async def list_orders(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    orders = (await db.scalars(select(InboundServiceOrder).order_by(InboundServiceOrder.id.desc()))).all()
    return {"orders": [{
        "id": o.id, "code": o.code, "customer_id": o.customer_id,
        "customer_name": o.customer.name if o.customer else None,
        "project_code": o.project_code, "project_name": o.project_name,
        "material": o.material, "grade": o.grade, "status": o.status,
        "allowed_grade_substitutes": o.allowed_grade_substitutes,
        "items": [{"id": i.id, "length_mm": i.length_mm, "quantity": i.quantity,
                   "produced_count": i.produced_count} for i in o.items],
        "created_at": _iso(o.created_at),
    } for o in orders]}


class ProcessIn(BaseModel):
    service_order_id: int
    material_id: int
    length_mm: int = Field(gt=0)
    idempotency_key: str
    item_id: int | None = None
    note: str = ""


@router.post("/inbound/processings")
async def process(body: ProcessIn, db: AsyncSession = Depends(get_db),
                  user: User = Depends(require_roles("planner", "cutter"))):
    try:
        res = await svc.execute_processing(
            db, order_id=body.service_order_id, material_id=body.material_id,
            length_mm=body.length_mm, idempotency_key=body.idempotency_key, actor=user,
            item_id=body.item_id, note=body.note)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return res


@router.get("/inbound/processings")
async def list_processings(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    procs = (await db.scalars(select(MaterialProcessing).order_by(MaterialProcessing.id.desc()))).all()
    customers = {c.id: c for c in (await db.scalars(select(Customer))).all()}
    return {"processings": [processing_dict(p, customers) for p in procs]}


# ----------------------------------------------------------------------------- returns


class ReturnIn(BaseModel):
    customer_id: int
    material: str = "Q235方钢"
    grade: str = "A"
    requested_mm: int = 0
    return_kind: str = "cut_segment"
    reason: str = ""


@router.post("/inbound/returns")
async def create_return(body: ReturnIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_roles("planner"))):
    try:
        r = await svc.create_return(db, customer_id=body.customer_id, actor=user,
                                    material=body.material, grade=body.grade,
                                    requested_mm=body.requested_mm, return_kind=body.return_kind,
                                    reason=body.reason)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)


@router.get("/inbound/returns")
async def list_returns(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    rs = (await db.scalars(select(MaterialReturn).order_by(MaterialReturn.id.desc()))).all()
    return {"returns": [return_dict(r) for r in rs]}


@router.get("/inbound/returns/{return_id}")
async def get_return(return_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(current_user)):
    r = await db.get(MaterialReturn, return_id)
    if r is None:
        raise HTTPException(404, "退料单不存在")
    return return_dict(r)


class AllocIn(BaseModel):
    material_id: int
    kind: str = "segment"
    length_mm: int | None = None


class AllocationsIn(BaseModel):
    allocations: list[AllocIn]


@router.post("/inbound/returns/{return_id}/allocations")
async def set_allocations(return_id: int, body: AllocationsIn,
                          db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_roles("planner"))):
    try:
        r = await svc.set_allocations(db, return_id, [a.model_dump() for a in body.allocations])
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)


class SuggestIn(BaseModel):
    customer_id: int
    material: str = "Q235方钢"
    grade: str = "A"
    want_mm: int = Field(gt=0)


@router.post("/inbound/returns/suggest")
async def suggest(body: SuggestIn, db: AsyncSession = Depends(get_db),
                  user: User = Depends(require_roles("planner"))):
    return await svc.suggest_allocations(db, body.customer_id, body.material, body.grade, body.want_mm)


@router.post("/inbound/returns/{return_id}/approve")
async def approve_return(return_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_roles("planner"))):
    try:
        r = await svc.approve_return(db, return_id, user)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)


class DeliverIn(BaseModel):
    idempotency_key: str | None = None


@router.post("/inbound/returns/{return_id}/deliver")
async def deliver_return(return_id: int, body: DeliverIn | None = None,
                         db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_roles("planner", "picker", "cutter"))):
    body = body or DeliverIn()
    try:
        res = await svc.deliver_return(db, return_id, user, body.idempotency_key)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return res


class NegotiateIn(BaseModel):
    reason: str = ""


@router.post("/inbound/returns/{return_id}/negotiate")
async def negotiate_return(return_id: int, body: NegotiateIn | None = None,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(require_roles("planner"))):
    body = body or NegotiateIn()
    try:
        r = await svc.negotiate_return(db, return_id, body.reason, user)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)


@router.post("/inbound/returns/{return_id}/cancel")
async def cancel_return(return_id: int, body: NegotiateIn | None = None,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_roles("planner"))):
    body = body or NegotiateIn()
    try:
        r = await svc.cancel_return(db, return_id, user, body.reason)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)


# ---------------------------------------------------------------------- compensation


class CaseIn(BaseModel):
    customer_id: int
    incident_type: str = "lost"
    material_id: int | None = None
    affected_equity_mm: int | None = None
    description: str = ""
    grade_to: str | None = None


@router.get("/inbound/compensations")
async def list_cases(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    cs = (await db.scalars(select(CompensationCase).order_by(CompensationCase.id.desc()))).all()
    return {"cases": [case_dict(c) for c in cs]}


@router.post("/inbound/compensations")
async def file_case(body: CaseIn, db: AsyncSession = Depends(get_db),
                    user: User = Depends(require_roles("planner", "inspector"))):
    try:
        c = await svc.file_compensation(
            db, customer_id=body.customer_id, actor=user, incident_type=body.incident_type,
            material_id=body.material_id, affected_equity_mm=body.affected_equity_mm,
            description=body.description, grade_to=body.grade_to)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(c)
    return case_dict(c)


class ResolveIn(BaseModel):
    resolution_type: str
    compensate_mm: int | None = None
    amount_cents: int = 0
    note: str = ""


@router.post("/inbound/compensations/{case_id}/resolve")
async def resolve_case(case_id: int, body: ResolveIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_roles("planner"))):
    try:
        c = await svc.resolve_compensation(
            db, case_id, user, resolution_type=body.resolution_type,
            compensate_mm=body.compensate_mm, amount_cents=body.amount_cents, note=body.note)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(c)
    return case_dict(c)


# ---------------------------------------------------------------------------- equity


@router.get("/inbound/equity")
async def all_equity(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    customers = (await db.scalars(select(Customer).order_by(Customer.id))).all()
    out = []
    for c in customers:
        pools = await _customer_pools(db, c.id)
        out.append({"customer": customer_brief(c), "pools": pools})
    entries = (await db.scalars(select(EquityEntry).order_by(EquityEntry.id.desc()).limit(500))).all()
    return {"customers": out, "entries": [entry_dict(e) for e in entries]}


@router.get("/inbound/reconciliation")
async def reconciliation(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    return await svc.reconciliation(db)


@router.post("/inbound/demo/ab")
async def demo_ab(db: AsyncSession = Depends(get_db), user: User = Depends(require_roles("planner"))):
    try:
        res = await svc.load_demo_ab(db, user)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    return res


# =================================================================== customer /my


@router.get("/my/overview")
async def my_overview(customer: Customer = Depends(current_customer),
                      db: AsyncSession = Depends(get_db)):
    cid = customer.id
    pools = await _customer_pools(db, cid)
    entries = (await db.scalars(
        select(EquityEntry).where(EquityEntry.customer_id == cid).order_by(EquityEntry.id.desc())
    )).all()
    receipts = (await db.scalars(
        select(MaterialReceipt).where(MaterialReceipt.customer_id == cid).order_by(MaterialReceipt.id.desc())
    )).all()
    auths = (await db.scalars(
        select(SubstitutionAuthorization).where(SubstitutionAuthorization.customer_id == cid)
        .order_by(SubstitutionAuthorization.id.desc())
    )).all()
    orders = (await db.scalars(
        select(InboundServiceOrder).where(InboundServiceOrder.customer_id == cid)
        .order_by(InboundServiceOrder.id.desc())
    )).all()
    returns = (await db.scalars(
        select(MaterialReturn).where(MaterialReturn.customer_id == cid).order_by(MaterialReturn.id.desc())
    )).all()
    cases = (await db.scalars(
        select(CompensationCase).where(CompensationCase.customer_id == cid).order_by(CompensationCase.id.desc())
    )).all()
    mats = (await db.scalars(
        select(CustomerMaterial).where(
            (CustomerMaterial.customer_id == cid) | (CustomerMaterial.owner_customer_id == cid)
        ).order_by(CustomerMaterial.id.desc())
    )).all()
    procs = (await db.scalars(
        select(MaterialProcessing).where(MaterialProcessing.customer_id == cid)
        .order_by(MaterialProcessing.id.desc())
    )).all()
    customers = {c.id: c for c in (await db.scalars(select(Customer))).all()}
    return {
        "customer": customer_brief(customer),
        "pools": pools,
        "entries": [entry_dict(e) for e in entries],
        "receipts": [receipt_dict(r) for r in receipts],
        "authorizations": [auth_dict(a, customers) for a in auths],
        "orders": [{"id": o.id, "code": o.code, "project_code": o.project_code,
                    "material": o.material, "grade": o.grade, "status": o.status,
                    "items": [{"length_mm": i.length_mm, "quantity": i.quantity,
                               "produced_count": i.produced_count} for i in o.items]} for o in orders],
        "processings": [processing_dict(p, customers) for p in procs],
        "returns": [return_dict(r) for r in returns],
        "cases": [case_dict(c) for c in cases],
        "materials": [material_dict(m) for m in mats],
    }


@router.get("/my/equity")
async def my_equity(customer: Customer = Depends(current_customer), db: AsyncSession = Depends(get_db)):
    pools = await _customer_pools(db, customer.id)
    entries = (await db.scalars(
        select(EquityEntry).where(EquityEntry.customer_id == customer.id).order_by(EquityEntry.id)
    )).all()
    return {"pools": pools, "entries": [entry_dict(e) for e in entries]}


@router.post("/my/receipts/{receipt_id}/confirm")
async def my_confirm_receipt(receipt_id: int, body: ConfirmIn | None = None,
                             customer: Customer = Depends(current_customer),
                             db: AsyncSession = Depends(get_db),
                             user: User = Depends(current_user)):
    rc = await db.get(MaterialReceipt, receipt_id)
    if rc is None or rc.customer_id != customer.id:
        raise HTTPException(404, "收货单不存在")
    body = body or ConfirmIn()
    try:
        rc2, duplicate = await svc.confirm_receipt(
            db, receipt_id, user, accept=body.accept, measured_overrides=body.measured_overrides)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(rc2)
    return {"duplicate": duplicate, "receipt": receipt_dict(rc2)}


class MyAuthIn(BaseModel):
    counterparty_id: int | None = None
    material: str = "Q235方钢"
    grade: str = "A"
    same_grade_only: bool = True
    allowed_grades: list[str] = []
    equal_quantity_only: bool = True
    allow_common_pool: bool = True
    project_codes: list[str] = []
    consent_text: str = ""
    pool_existing: bool = True


@router.post("/my/authorizations")
async def my_create_auth(body: MyAuthIn, customer: Customer = Depends(current_customer),
                         db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    try:
        a = await svc.create_authorization(
            db, customer_id=customer.id, actor=user, active=True,
            counterparty_id=body.counterparty_id, material=body.material, grade=body.grade,
            same_grade_only=body.same_grade_only, allowed_grades=body.allowed_grades,
            equal_quantity_only=body.equal_quantity_only, allow_common_pool=body.allow_common_pool,
            project_codes=body.project_codes, consent_text=body.consent_text,
            pool_existing=body.pool_existing)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(a)
    return auth_dict(a)


@router.post("/my/authorizations/{auth_id}/consent")
async def my_consent_auth(auth_id: int, customer: Customer = Depends(current_customer),
                          db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    try:
        a = await svc.consent_authorization(db, auth_id, customer, user)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(a)
    return auth_dict(a)


@router.post("/my/authorizations/{auth_id}/revoke")
async def my_revoke_auth(auth_id: int, body: RevokeIn | None = None,
                         customer: Customer = Depends(current_customer),
                         db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    body = body or RevokeIn()
    try:
        a = await svc.revoke_authorization(db, auth_id, user, body.reason)
        if a.customer_id != customer.id:
            raise DomainError("只能撤销本客户的授权", code="not_owner")
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(a)
    return auth_dict(a)


class MyReturnIn(BaseModel):
    material: str = "Q235方钢"
    grade: str = "A"
    requested_mm: int = Field(gt=0)
    return_kind: str = "cut_segment"
    reason: str = ""


@router.post("/my/returns")
async def my_request_return(body: MyReturnIn, customer: Customer = Depends(current_customer),
                            db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    try:
        r = await svc.create_return(db, customer_id=customer.id, actor=user, material=body.material,
                                    grade=body.grade, requested_mm=body.requested_mm,
                                    return_kind=body.return_kind, reason=body.reason)
        await db.commit()
    except DomainError as exc:
        await db.rollback(); raise _conflict(exc) from exc
    await db.refresh(r)
    return return_dict(r)
