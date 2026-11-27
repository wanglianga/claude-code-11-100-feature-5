"""Business logic for customer-supplied material ownership & equity.

The invariant every function here protects is:

    for each (material):  Σ customer equity balances
        == Σ physical remaining mm of on-hand supplied materials
           + mm of open LOST compensation claims

Approved return orders additionally encumber a customer's *available* equity
(balance − approved-return cost); nothing is deducted as returned until the
concrete return is really cut/delivered.  See docs/design.md for the worked
A/B posting table.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Role, User
from ..security import hash_password
from ..inbound_models import (
    ALLOC_CANCELLED,
    ALLOC_DELIVERED,
    ALLOC_LOCKED,
    ALLOC_PLANNED,
    AUTH_ACTIVE,
    AUTH_PENDING,
    AUTH_REVOKED,
    COMP_DONE,
    COMP_OPEN,
    CUSTODY_ISOLATED,
    CUSTODY_POOL,
    EQ_ADJUST,
    EQ_COMP_IN,
    EQ_CONSUME,
    EQ_GRADE_IN,
    EQ_GRADE_OUT,
    EQ_RECEIPT,
    EQ_RETURN,
    EQ_RETURN_KERF,
    EQ_SUB_IN,
    EQ_SUB_OUT,
    EQ_WRITEOFF,
    INCIDENT_LOST,
    MAT_CONSUMED,
    MAT_DELIVERED,
    MAT_DOWNGRADED,
    MAT_IN_STOCK,
    MAT_LOST,
    MAT_PARTIAL,
    MAT_PENDING,
    MAT_RETURNED,
    ON_HAND_STATUSES,
    RECEIPT_CONFIRMED,
    RECEIPT_DRAFT,
    RET_APPROVED,
    RET_CANCELLED,
    RET_DELIVERED,
    RET_DRAFT,
    RET_NEGOTIATION,
    Customer,
    CustomerMaterial,
    CompensationCase,
    EquityEntry,
    InboundServiceOrder,
    InboundServiceItem,
    MaterialProcessing,
    MaterialReceipt,
    MaterialReturn,
    ReturnAllocation,
    SubstitutionAuthorization,
)
from .common import DomainError, audit, next_code

KERF = settings.kerf_mm


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _group() -> str:
    return f"SG-{_now():%m%d%H%M%S}-{secrets.token_hex(2)}"


def overlap_defect(start: int, end: int, zones: list[dict]) -> dict | None:
    for z in zones or []:
        zs, ze = int(z["start_mm"]), int(z["end_mm"])
        if start < ze and end > zs:
            return {"start_mm": zs, "end_mm": ze, "reason": z.get("reason", "")}
    return None


# --------------------------------------------------------------------------- customers


async def lock_customers(db: AsyncSession, ids) -> None:
    ordered = sorted({int(i) for i in ids if i is not None})
    if not ordered:
        return
    await db.scalars(
        select(Customer).where(Customer.id.in_(ordered)).order_by(Customer.id).with_for_update()
    )


async def lock_material(db: AsyncSession, material_id: int) -> CustomerMaterial | None:
    """Lock the physical bar row AND read the latest committed mm.

    A plain ``get(..., with_for_update=True)`` can return an identity-map cached
    instance loaded before the lock; ``populate_existing`` forces the
    ``SELECT ... FOR UPDATE`` row's fresh values to overwrite that stale state,
    which is what makes two concurrent claims on one bar serialise correctly.
    """
    return await db.scalar(
        select(CustomerMaterial)
        .where(CustomerMaterial.id == material_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def get_customer_by_user(db: AsyncSession, user: User) -> Customer | None:
    return await db.scalar(select(Customer).where(Customer.user_id == user.id))


async def create_customer(
    db: AsyncSession,
    *,
    code: str | None,
    name: str,
    actor: User | None,
    contact: str = "",
    phone: str = "",
    note: str = "",
    username: str | None = None,
    password: str | None = None,
) -> Customer:
    code = code or await next_code(db, Customer, "C")
    exists = await db.scalar(select(Customer).where(Customer.code == code))
    if exists:
        raise DomainError(f"客户编号 {code} 已存在", code="customer_code_exists")
    user_id = None
    if username:
        u = await db.scalar(select(User).where(User.username == username))
        if u is not None:
            raise DomainError(f"登录账号 {username} 已存在", code="username_exists")
        user = User(
            username=username,
            display_name=name,
            role=Role.CUSTOMER,
            password_hash=hash_password(password or "cust123"),
        )
        db.add(user)
        await db.flush()
        user_id = user.id
    c = Customer(code=code, name=name, contact=contact, phone=phone, note=note, user_id=user_id)
    db.add(c)
    await db.flush()
    await audit(db, actor=actor, action="inbound.customer.create", entity="customer",
                entity_id=c.id, payload={"code": c.code, "name": c.name, "username": username})
    return c


async def ensure_demo_customers(db: AsyncSession) -> None:
    """Idempotent seed of the A/B sample customer logins."""
    demos = [
        ("CUST-A", "客户 A · 甲钢结构", "customera", "cust123"),
        ("CUST-B", "客户 B · 乙机械", "customerb", "cust123"),
    ]
    for code, name, username, pwd in demos:
        c = await db.scalar(select(Customer).where(Customer.code == code))
        if c is None:
            u = await db.scalar(select(User).where(User.username == username))
            if u is None:
                u = User(username=username, display_name=name, role=Role.CUSTOMER,
                         password_hash=hash_password(pwd))
                db.add(u)
                await db.flush()
            c = Customer(code=code, name=name, user_id=u.id, contact=username)
            db.add(c)
    await db.commit()


# ---------------------------------------------------------------------------- equity


async def equity_balance(db: AsyncSession, customer_id: int, material: str, grade: str) -> int:
    val = await db.scalar(
        select(func.coalesce(func.sum(EquityEntry.delta_mm), 0)).where(
            EquityEntry.customer_id == customer_id,
            EquityEntry.material == material,
            EquityEntry.grade == grade,
        )
    )
    return int(val or 0)


async def held_for_returns(
    db: AsyncSession, customer_id: int, material: str, grade: str, exclude_return_id: int | None = None
) -> int:
    q = select(func.coalesce(func.sum(MaterialReturn.equity_cost_mm), 0)).where(
        MaterialReturn.customer_id == customer_id,
        MaterialReturn.material == material,
        MaterialReturn.grade == grade,
        MaterialReturn.status == RET_APPROVED,
    )
    if exclude_return_id is not None:
        q = q.where(MaterialReturn.id != exclude_return_id)
    return int(await db.scalar(q) or 0)


async def available_equity(
    db: AsyncSession, customer_id: int, material: str, grade: str, exclude_return_id: int | None = None
) -> int:
    bal = await equity_balance(db, customer_id, material, grade)
    held = await held_for_returns(db, customer_id, material, grade, exclude_return_id)
    return bal - held


async def post_entry(
    db: AsyncSession,
    *,
    customer_id: int,
    material: str,
    grade: str,
    delta: int,
    entry_type: str,
    actor: User | None = None,
    idem: str | None = None,
    settlement_group: str | None = None,
    counterparty_id: int | None = None,
    receipt_id: int | None = None,
    processing_id: int | None = None,
    return_id: int | None = None,
    compensation_id: int | None = None,
    memo: str = "",
) -> EquityEntry:
    if idem:
        prior = await db.scalar(select(EquityEntry).where(EquityEntry.idempotency_key == idem))
        if prior is not None:
            return prior
    bal = await equity_balance(db, customer_id, material, grade)
    e = EquityEntry(
        customer_id=customer_id,
        material=material,
        grade=grade,
        delta_mm=int(delta),
        balance_after_mm=bal + int(delta),
        entry_type=entry_type,
        settlement_group=settlement_group,
        counterparty_id=counterparty_id,
        receipt_id=receipt_id,
        processing_id=processing_id,
        return_id=return_id,
        compensation_id=compensation_id,
        memo=memo,
        idempotency_key=idem,
        created_by=actor.id if actor else None,
    )
    db.add(e)
    await db.flush()
    return e


# --------------------------------------------------------------------------- receipts


async def create_receipt(
    db: AsyncSession,
    *,
    customer_id: int,
    actor: User | None,
    material: str = "Q235方钢",
    grade: str = "A",
    items: list[dict],
    allowed_project_codes: list[str] | None = None,
    code: str | None = None,
    scan_code: str | None = None,
    carrier: str = "",
    delivery_note_no: str = "",
    note: str = "",
) -> tuple[MaterialReceipt, bool]:
    """Create a receipt + pending physical materials.

    Idempotent on ``scan_code``: re-submitting the same barcode returns the
    existing receipt with ``duplicate=True`` instead of creating double stock.
    """
    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise DomainError("客户不存在", code="customer_not_found")
    if not items:
        raise DomainError("至少登记一根/件来料", code="empty_receipt")

    scan_code = (scan_code or code or "").strip()
    if scan_code:
        existing = await db.scalar(select(MaterialReceipt).where(MaterialReceipt.scan_code == scan_code))
        if existing is not None:
            existing.scan_count += 1
            return existing, True
    else:
        scan_code = await next_code(db, MaterialReceipt, "INSCAN")

    code = code or await next_code(db, MaterialReceipt, "RC")
    rc = MaterialReceipt(
        code=code,
        scan_code=scan_code,
        customer_id=customer_id,
        status=RECEIPT_DRAFT,
        material=material,
        grade=grade,
        allowed_project_codes=allowed_project_codes or [],
        carrier=carrier,
        delivery_note_no=delivery_note_no,
        note=note,
        first_scanned_at=_now(),
        created_by=actor.id if actor else None,
    )
    db.add(rc)
    await db.flush()
    for idx, it in enumerate(items):
        measured = int(it.get("measured_length_mm") or it.get("length_mm") or 0)
        if measured <= 0:
            raise DomainError("实测长度必须为正整数", code="bad_length")
        nominal = int(it.get("nominal_length_mm") or measured)
        tag = (it.get("tag") or "").strip() or f"IN-{grade}-{measured}-{rc.id}-{idx + 1:02d}"
        if await db.scalar(select(CustomerMaterial).where(CustomerMaterial.tag == tag)):
            raise DomainError(f"来料物理编号 {tag} 已存在（疑似重复扫码）",
                              code="tag_already_received", extra={"tag": tag})
        m = CustomerMaterial(
            tag=tag,
            receipt_id=rc.id,
            customer_id=customer_id,
            owner_customer_id=customer_id,
            material=it.get("material") or material,
            grade=it.get("grade") or grade,
            nominal_length_mm=nominal,
            measured_length_mm=measured,
            original_length_mm=measured,
            remaining_length_mm=measured,
            defect_zones=it.get("defect_zones") or [],
            status=MAT_PENDING,
            location=it.get("location") or "来料待检区",
            note=it.get("note") or "",
        )
        db.add(m)
    await db.flush()
    await audit(db, actor=actor, action="inbound.receipt.create", entity="receipt",
                entity_id=rc.id, payload={"code": rc.code, "scan_code": scan_code, "items": len(items)})
    return rc, False


async def scan_code(db: AsyncSession, code: str) -> dict:
    """Idempotent barcode lookup for the hand-held scanner."""
    code = (code or "").strip()
    rc = await db.scalar(
        select(MaterialReceipt).where(
            (MaterialReceipt.scan_code == code) | (MaterialReceipt.code == code)
        )
    )
    if rc is not None:
        first = rc.scan_count <= 1
        rc.scan_count += 1
        return {"kind": "receipt", "duplicate": not first, "receipt_id": rc.id, "code": rc.code}
    mat = await db.scalar(select(CustomerMaterial).where(CustomerMaterial.tag == code))
    if mat is not None:
        return {"kind": "material_tag", "duplicate": True, "material_id": mat.id,
                "tag": mat.tag, "receipt_id": mat.receipt_id}
    raise DomainError(f"扫码 {code} 未找到对应收货单或来料编号", code="scan_not_found")


async def confirm_receipt(
    db: AsyncSession,
    receipt_id: int,
    actor: User | None,
    *,
    accept: bool = True,
    measured_overrides: dict | None = None,
) -> tuple[MaterialReceipt, bool]:
    """Customer confirms measured length / grade / quantity -> equity posts."""
    rc = await db.get(MaterialReceipt, receipt_id)
    if rc is None:
        raise DomainError("收货单不存在", code="receipt_not_found")
    if rc.status == RECEIPT_CONFIRMED:
        return rc, True
    if not accept:
        rc.status = "disputed"
        await audit(db, actor=actor, action="inbound.receipt.dispute", entity="receipt",
                    entity_id=rc.id, payload={})
        return rc, False

    await lock_customers(db, [rc.customer_id])
    overrides = measured_overrides or {}
    # Query items explicitly: in a same-session composition (e.g. the demo
    # loader) ``rc`` may be an identity-map instance whose selectin ``items``
    # collection was never loaded, and touching it would lazy-IO.
    rc_items = (await db.scalars(
        select(CustomerMaterial).where(CustomerMaterial.receipt_id == rc.id)
    )).all()
    total = 0
    grades: list[str] = []
    qty = 0
    for m in rc_items:
        new_len = overrides.get(str(m.id)) or overrides.get(m.id)
        if new_len is not None:
            new_len = int(new_len)
            if new_len <= 0:
                raise DomainError("确认的实测长度必须为正", code="bad_length")
            m.measured_length_mm = new_len
            m.original_length_mm = new_len
            m.remaining_length_mm = new_len
        m.status = MAT_IN_STOCK
        m.location = "来料区"
        total += m.measured_length_mm
        grades.append(m.grade)
        qty += 1
        await post_entry(
            db,
            customer_id=rc.customer_id,
            material=m.material,
            grade=m.grade,
            delta=m.measured_length_mm,
            entry_type=EQ_RECEIPT,
            actor=actor,
            idem=f"rcpt:{rc.id}:mat:{m.id}",
            receipt_id=rc.id,
            memo=f"来料收货确认 {m.tag} 实测 {m.measured_length_mm}mm",
        )
    rc.status = RECEIPT_CONFIRMED
    rc.confirmed_at = _now()
    rc.confirmed_by = actor.id if actor else None
    rc.confirmation_snapshot = {
        "quantity": qty,
        "total_length_mm": total,
        "grades": grades,
        "confirmed_at": rc.confirmed_at.isoformat(),
    }
    await audit(db, actor=actor, action="inbound.receipt.confirm", entity="receipt",
                entity_id=rc.id, payload={"quantity": qty, "total_mm": total})
    return rc, False


# ---------------------------------------------------------------------------- auths


async def create_authorization(
    db: AsyncSession,
    *,
    customer_id: int,
    actor: User | None,
    active: bool,
    material: str = "Q235方钢",
    grade: str = "A",
    counterparty_id: int | None = None,
    same_grade_only: bool = True,
    allowed_grades: list[str] | None = None,
    equal_quantity_only: bool = True,
    allow_common_pool: bool = True,
    project_codes: list[str] | None = None,
    consent_text: str = "",
    pool_existing: bool = False,
) -> SubstitutionAuthorization:
    c = await db.get(Customer, customer_id)
    if c is None:
        raise DomainError("客户不存在", code="customer_not_found")
    if counterparty_id is not None and await db.get(Customer, counterparty_id) is None:
        raise DomainError("指定的对方客户不存在", code="counterparty_not_found")
    auth = SubstitutionAuthorization(
        code=await next_code(db, SubstitutionAuthorization, "AUTH"),
        customer_id=customer_id,
        counterparty_id=counterparty_id,
        material=material,
        grade=grade,
        same_grade_only=same_grade_only,
        allowed_grades=allowed_grades or ([grade] if same_grade_only else []),
        equal_quantity_only=equal_quantity_only,
        allow_common_pool=allow_common_pool,
        project_codes=project_codes or [],
        consent_text=consent_text or "双方接受等量、同级材料的共同加工与获准代用，按实际消耗移转可用材料权益。",
        status=AUTH_ACTIVE if active else AUTH_PENDING,
        consented_at=_now() if active else None,
        consented_by=actor.id if active and actor else None,
        created_by=actor.id if actor else None,
    )
    db.add(auth)
    await db.flush()
    if active and pool_existing:
        await pool_customer_materials(db, customer_id, material, grade, actor)
    await audit(db, actor=actor,
                action="inbound.auth.consent" if active else "inbound.auth.invite",
                entity="authorization", entity_id=auth.id,
                payload={"customer": c.code, "active": active, "counterparty_id": counterparty_id})
    return auth


async def consent_authorization(db: AsyncSession, auth_id: int, customer: Customer, actor: User) -> SubstitutionAuthorization:
    auth = await db.get(SubstitutionAuthorization, auth_id)
    if auth is None:
        raise DomainError("授权不存在", code="auth_not_found")
    if auth.customer_id != customer.id:
        raise DomainError("只能由客户本人确认自己的替代授权", code="not_owner")
    if auth.status == AUTH_ACTIVE:
        return auth
    if auth.status == AUTH_REVOKED:
        raise DomainError("该授权已撤销，不能再同意；请新建授权", code="auth_revoked")
    auth.status = AUTH_ACTIVE
    auth.consented_at = _now()
    auth.consented_by = actor.id
    await pool_customer_materials(db, customer.id, auth.material, auth.grade, actor)
    await audit(db, actor=actor, action="inbound.auth.consent", entity="authorization",
                entity_id=auth.id, payload={})
    return auth


async def revoke_authorization(db: AsyncSession, auth_id: int, actor: User, reason: str = "") -> SubstitutionAuthorization:
    auth = await db.get(SubstitutionAuthorization, auth_id)
    if auth is None:
        raise DomainError("授权不存在", code="auth_not_found")
    if auth.status != AUTH_REVOKED:
        auth.status = AUTH_REVOKED
        auth.revoked_at = _now()
        auth.revoked_by = actor.id
        auth.revoke_reason = reason or "客户撤销代用授权"
        await audit(db, actor=actor, action="inbound.auth.revoke", entity="authorization",
                    entity_id=auth.id, payload={"reason": reason})
    # Revocation never rewrites prior entries / delivered pieces.
    return auth


async def pool_customer_materials(
    db: AsyncSession, customer_id: int, material: str, grade: str, actor: User | None
) -> int:
    mats = (await db.scalars(
        select(CustomerMaterial).where(
            CustomerMaterial.owner_customer_id == customer_id,
            CustomerMaterial.material == material,
            CustomerMaterial.grade == grade,
            CustomerMaterial.status.in_([MAT_IN_STOCK, MAT_PARTIAL]),
        )
    )).all()
    for m in mats:
        m.pooled = True
        m.custody_mode = CUSTODY_POOL
    return len(mats)


async def set_material_pooled(db: AsyncSession, material_id: int, pooled: bool, actor: User) -> CustomerMaterial:
    m = await db.get(CustomerMaterial, material_id)
    if m is None:
        raise DomainError("来料实物不存在", code="material_not_found")
    if pooled:
        has_auth = await db.scalar(
            select(SubstitutionAuthorization).where(
                SubstitutionAuthorization.customer_id == m.owner_customer_id,
                SubstitutionAuthorization.status == AUTH_ACTIVE,
                SubstitutionAuthorization.material == m.material,
            )
        )
        if has_auth is None:
            raise DomainError("该客户尚未有效同意共同加工/代用，不能把其来料纳入共同池；不得替客户同意混用",
                              code="no_pool_consent")
    m.pooled = pooled
    m.custody_mode = CUSTODY_POOL if pooled else CUSTODY_ISOLATED
    await audit(db, actor=actor, action="inbound.material.pool", entity="material",
                entity_id=m.id, payload={"pooled": pooled, "tag": m.tag})
    return m


async def _party_authorization(
    db: AsyncSession, from_customer: int, to_customer: int, material: str, grade: str, project: str
) -> SubstitutionAuthorization | None:
    auths = (await db.scalars(
        select(SubstitutionAuthorization).where(
            SubstitutionAuthorization.customer_id == from_customer,
            SubstitutionAuthorization.status == AUTH_ACTIVE,
            SubstitutionAuthorization.material == material,
            SubstitutionAuthorization.allow_common_pool.is_(True),
        )
    )).all()
    for a in auths:
        if a.counterparty_id not in (None, to_customer):
            continue
        grades = set(a.allowed_grades or []) | {a.grade}
        if grade not in grades:
            continue
        if a.project_codes and project not in a.project_codes:
            continue
        return a
    return None


async def find_mutual_authorization(
    db: AsyncSession, order_customer: int, owner_customer: int, material: str, grade: str, project: str
):
    """Return (order_side_auth, owner_side_auth) or raise. Must be active at cut time."""
    a_order = await _party_authorization(db, order_customer, owner_customer, material, grade, project)
    a_owner = await _party_authorization(db, owner_customer, order_customer, material, grade, project)
    if a_order and a_owner:
        return a_order, a_owner
    # Helpful distinction for the "revoked before cutting" scenario.
    revoked = (await db.scalars(
        select(SubstitutionAuthorization).where(
            SubstitutionAuthorization.status == AUTH_REVOKED,
            SubstitutionAuthorization.material == material,
        )
    )).all()
    if revoked:
        raise DomainError(
            "替代/共同加工授权已在开切前撤销，尚未执行的加工不得使用他人来料；已交付成品与已结转权益保留",
            code="authorization_revoked",
            extra={"next_action": "改用本客户逐根隔离的原材，或由双方重新签署有效授权"},
        )
    raise DomainError(
        "缺少双方有效的同级等量替代/共同加工授权，不能使用其他客户的来料；未接受共同加工的客户只能逐根隔离",
        code="substitution_not_authorized",
        extra={"order_side": bool(a_order), "owner_side": bool(a_owner),
               "next_action": "由客户本人完成双向替代授权，或改用隔离原材"},
    )


# ---------------------------------------------------------------------- service orders


async def create_service_order(
    db: AsyncSession,
    *,
    customer_id: int,
    actor: User | None,
    project_code: str,
    material: str,
    grade: str,
    items: list[dict],
    project_name: str = "",
    allowed_grade_substitutes: list[str] | None = None,
    note: str = "",
) -> InboundServiceOrder:
    if await db.get(Customer, customer_id) is None:
        raise DomainError("客户不存在", code="customer_not_found")
    if not project_code:
        raise DomainError("必须填写项目/工单号，以便加工前核对允许项目", code="project_required")
    if not items:
        raise DomainError("至少一条加工规格", code="empty_items")
    so = InboundServiceOrder(
        code=await next_code(db, InboundServiceOrder, "ISO"),
        customer_id=customer_id,
        project_code=project_code,
        project_name=project_name,
        material=material,
        grade=grade,
        allowed_grade_substitutes=allowed_grade_substitutes or [],
        note=note,
        created_by=actor.id if actor else None,
    )
    db.add(so)
    await db.flush()
    for it in items:
        length = int(it["length_mm"])
        qty = int(it.get("quantity", 1))
        if length <= 0 or qty <= 0:
            raise DomainError("长度/数量必须为正", code="bad_item")
        db.add(InboundServiceItem(order_id=so.id, length_mm=length, quantity=qty))
    await db.flush()
    await audit(db, actor=actor, action="inbound.order.create", entity="service_order",
                entity_id=so.id, payload={"code": so.code, "customer": customer_id})
    return so


# ------------------------------------------------------------------------- processing


async def execute_processing(
    db: AsyncSession,
    *,
    order_id: int,
    material_id: int,
    length_mm: int,
    idempotency_key: str,
    actor: User,
    item_id: int | None = None,
    note: str = "",
) -> dict:
    key = (idempotency_key or "").strip()
    if not key:
        raise DomainError("必须提供幂等键，防止重复领用/重复结转", code="missing_idempotency_key")

    prior = await db.scalar(select(MaterialProcessing).where(MaterialProcessing.idempotency_key == key))
    if prior is not None:
        return {"duplicate": True, "processing_id": prior.id, "code": prior.code,
                "message": "该笔加工/结转已处理，返回首次结果，不重复扣减权益或物料"}

    length = int(length_mm)
    if length <= 0:
        raise DomainError("切割长度必须为正", code="bad_length")

    order = await db.get(InboundServiceOrder, order_id)
    if order is None:
        raise DomainError("加工服务订单不存在", code="order_not_found")
    if order.status == "cancelled":
        raise DomainError("服务订单已取消，不能加工", code="order_cancelled")
    material_head = await db.get(CustomerMaterial, material_id)
    if material_head is None:
        raise DomainError("来料实物不存在", code="material_not_found")

    order_customer = order.customer_id
    owner_customer = material_head.owner_customer_id

    # Consistent lock order: customers first (sorted), then the physical bar.
    await lock_customers(db, [order_customer, owner_customer])
    material = await lock_material(db, material_id)
    order = await db.get(InboundServiceOrder, order_id)

    # Re-check idempotency under lock.
    prior = await db.scalar(select(MaterialProcessing).where(MaterialProcessing.idempotency_key == key))
    if prior is not None:
        return {"duplicate": True, "processing_id": prior.id, "code": prior.code}

    gross = length + material.kerf_mm

    # ---- physical feasibility (must also respect approved-return reservations)
    if material.status not in (MAT_IN_STOCK, MAT_PARTIAL):
        raise DomainError(f"来料 {material.tag} 当前状态 {material.status}，不能开切",
                          code="bad_material_status")
    promiseable = material.remaining_length_mm - material.reserved_mm
    if gross > promiseable:
        raise DomainError(
            f"原材 {material.tag} 可分配长度不足：本次需 {gross}mm（{length}+锯缝{material.kerf_mm}），"
            f"未占用可用仅 {promiseable}mm（剩余 {material.remaining_length_mm}，退料预占 {material.reserved_mm}）",
            code="insufficient_material",
            extra={"need_mm": gross, "promiseable_mm": promiseable,
                   "remaining_mm": material.remaining_length_mm, "reserved_mm": material.reserved_mm},
        )

    # ---- material / grade / project scope checks
    if material.material != order.material:
        raise DomainError(
            f"材质不符：订单要求 {order.material}，实物为 {material.material}，不得使用未授权材质",
            code="material_mismatch",
        )
    accepted_grades = {order.grade} | set(order.allowed_grade_substitutes or [])
    if material.grade not in accepted_grades:
        raise DomainError(
            f"等级 {material.grade} 不在订单 {order.grade} 及许可替代 {sorted(accepted_grades)} 范围内",
            code="grade_not_allowed",
            extra={"allowed_grades": sorted(accepted_grades)},
        )
    receipt = await db.get(MaterialReceipt, material.receipt_id) if material.receipt_id else None
    if receipt and receipt.allowed_project_codes and order.project_code not in receipt.allowed_project_codes:
        raise DomainError(
            f"该来料仅允许用于项目 {receipt.allowed_project_codes}，订单项目 {order.project_code} 不在范围",
            code="project_not_allowed",
        )

    is_sub = owner_customer != order_customer
    auth_order = auth_owner = None
    if is_sub:
        # Isolation guard + mutual active authorization, checked AT CUT TIME.
        if not material.pooled:
            raise DomainError(
                f"原材 {material.tag} 为客户逐根隔离料，未进入共同加工池，不得为提高利用率擅自挪用",
                code="isolated_material",
                extra={"next_action": "仅可用于本客户订单，或由客户本人完成双向授权并纳入共同池"},
            )
        if receipt and False:
            pass
        auth_order, auth_owner = await find_mutual_authorization(
            db, order_customer, owner_customer, material.material, material.grade, order.project_code
        )

    # ---- defect guard on the exact head-advanced cut region
    start = material.cursor_mm
    end = start + length
    zone = overlap_defect(start, end, material.defect_zones)
    if zone is not None:
        raise DomainError(
            f"开切区域 {start}-{end}mm 与缺陷/禁切区 {zone['start_mm']}-{zone['end_mm']}mm 重叠，锯切守卫拒绝",
            code="defect_zone_violation",
            extra={"zone": zone, "start_mm": start, "end_mm": end,
                   "next_action": "调整起切位置/判废或转补偿案件，本次不扣权益、不耗物料"},
        )

    # ---- all checks passed: physical mutation
    group = _group()
    material.cursor_mm = end + material.kerf_mm
    material.remaining_length_mm -= gross
    if material.remaining_length_mm <= 0:
        material.status = MAT_CONSUMED
        material.remaining_length_mm = 0
    else:
        material.status = MAT_PARTIAL

    so_item = None
    if item_id:
        so_item = await db.get(InboundServiceItem, item_id)
        if so_item is not None:
            so_item.produced_count += 1
    if order.status == "open":
        order.status = "in_process"

    proc = MaterialProcessing(
        code=await next_code(db, MaterialProcessing, "PR"),
        idempotency_key=key,
        service_order_id=order.id,
        service_item_id=item_id,
        customer_id=order_customer,
        material_id=material.id,
        material_owner_id=owner_customer,
        output_length_mm=length,
        kerf_mm=material.kerf_mm,
        gross_mm=gross,
        start_mm=start,
        end_mm=end,
        is_substitution=is_sub,
        authorization_id=auth_order.id if auth_order else None,
        counter_authorization_id=auth_owner.id if auth_owner else None,
        settlement_group=group,
        note=note,
        executed_by=actor.id,
    )
    db.add(proc)
    await db.flush()

    # ---- equity carry-post
    # 1) Physical consumption is always charged to the bar's owner-of-record.
    await post_entry(
        db, customer_id=owner_customer, material=material.material, grade=material.grade,
        delta=-gross, entry_type=EQ_CONSUME, actor=actor,
        idem=f"pr:{proc.id}:consume", settlement_group=group,
        counterparty_id=order_customer if is_sub else None,
        processing_id=proc.id,
        memo=f"加工消耗 {proc.code}：{material.tag} 切 {length} + 锯缝 {material.kerf_mm}",
    )
    if is_sub:
        # 2) The substituting order owner bears the cost once via the transfer
        #    leg OUT; the bar owner receives the matching equity IN. This single
        #    compound carry-forward IS the substitute consumption — never post a
        #    second generic consumption debit to the order customer.
        await post_entry(
            db, customer_id=order_customer, material=material.material, grade=material.grade,
            delta=-gross, entry_type=EQ_SUB_OUT, actor=actor,
            idem=f"pr:{proc.id}:subout", settlement_group=group,
            counterparty_id=owner_customer, processing_id=proc.id,
            memo=f"获准代用消耗/权益转出 {gross}mm（成品 {length} 来自 {material.tag}）",
        )
        await post_entry(
            db, customer_id=owner_customer, material=material.material, grade=material.grade,
            delta=gross, entry_type=EQ_SUB_IN, actor=actor,
            idem=f"pr:{proc.id}:subin", settlement_group=group,
            counterparty_id=order_customer, processing_id=proc.id,
            memo=f"他人获准代用，权益转入 {gross}mm（对应结转 {proc.code}）",
        )

    await audit(db, actor=actor, action="inbound.processing.execute", entity="processing",
                entity_id=proc.id, payload={
                    "code": proc.code, "substitution": is_sub, "gross_mm": gross,
                    "material": material.tag, "group": group,
                })
    balances = {
        "order_customer_balance": await equity_balance(db, order_customer, material.material, material.grade),
        "owner_customer_balance": await equity_balance(db, owner_customer, material.material, material.grade),
    }
    return {
        "duplicate": False,
        "processing_id": proc.id,
        "code": proc.code,
        "settlement_group": group,
        "is_substitution": is_sub,
        "gross_mm": gross,
        "material_remaining_mm": material.remaining_length_mm,
        "balances": balances,
    }


# ---------------------------------------------------------------------------- returns


async def create_return(
    db: AsyncSession,
    *,
    customer_id: int,
    actor: User | None,
    material: str,
    grade: str,
    requested_mm: int = 0,
    return_kind: str = "cut_segment",
    reason: str = "",
) -> MaterialReturn:
    if await db.get(Customer, customer_id) is None:
        raise DomainError("客户不存在", code="customer_not_found")
    r = MaterialReturn(
        code=await next_code(db, MaterialReturn, "RT"),
        customer_id=customer_id,
        material=material,
        grade=grade,
        requested_mm=int(requested_mm or 0),
        return_kind=return_kind,
        status=RET_DRAFT,
        reason=reason,
        created_by=actor.id if actor else None,
    )
    db.add(r)
    await db.flush()
    return r


async def set_allocations(db: AsyncSession, return_id: int, allocations: list[dict]) -> MaterialReturn:
    r = await db.get(MaterialReturn, return_id, options=None)
    if r is None:
        raise DomainError("退料单不存在", code="return_not_found")
    if r.status not in (RET_DRAFT, RET_NEGOTIATION):
        raise DomainError("只有草稿/待协商退料单可以编制交付明细", code="bad_return_status")
    # Replace planned allocations.
    old = (await db.scalars(select(ReturnAllocation).where(ReturnAllocation.return_id == r.id))).all()
    for a in old:
        await db.delete(a)
    await db.flush()

    total_len = total_kerf = total_cost = 0
    for a in allocations:
        m = await db.get(CustomerMaterial, int(a["material_id"]))
        if m is None:
            raise DomainError("分配的来料实物不存在", code="material_not_found")
        kind = a.get("kind", "segment")
        if kind == "whole":
            length = m.remaining_length_mm
            kerf = 0
        else:
            length = int(a.get("length_mm") or 0)
            if length <= 0:
                raise DomainError("裁出段长度必须为正", code="bad_allocation_length")
            kerf = m.kerf_mm
        cost = length + kerf
        db.add(ReturnAllocation(
            return_id=r.id, material_id=m.id, kind=kind, length_mm=length,
            kerf_mm=kerf, equity_cost_mm=cost, status=ALLOC_PLANNED,
        ))
        total_len += length
        total_kerf += kerf
        total_cost += cost
    r.deliver_length_mm = total_len
    r.kerf_total_mm = total_kerf
    r.equity_cost_mm = total_cost
    if r.status == RET_NEGOTIATION:
        r.status = RET_DRAFT
        r.negotiation_reason = ""
    await db.flush()
    return r


async def suggest_allocations(
    db: AsyncSession, customer_id: int, material: str, grade: str, want_mm: int
) -> dict:
    """Find a concrete deliverable set. Ledger model: re-solve physical stock."""
    bal = await available_equity(db, customer_id, material, grade)
    if bal < want_mm:
        return {"feasible": False, "reason": "equity_short",
                "available_equity_mm": bal, "want_mm": want_mm,
                "next_action": "权益不足，不能退超过可用权益的材料"}
    mats = (await db.scalars(
        select(CustomerMaterial).where(
            CustomerMaterial.material == material,
            CustomerMaterial.grade == grade,
            CustomerMaterial.status.in_(list(ON_HAND_STATUSES)),
        ).order_by(CustomerMaterial.remaining_length_mm.desc())
    )).all()
    candidates = []
    physical_total = 0
    for m in mats:
        mine = m.owner_customer_id == customer_id
        if not (mine or m.pooled):
            continue
        avail = m.remaining_length_mm - m.reserved_mm
        if avail <= 0:
            continue
        candidates.append({"material_id": m.id, "tag": m.tag, "available_mm": avail,
                           "pooled": m.pooled, "owner_customer_id": m.owner_customer_id,
                           "kerf_mm": m.kerf_mm})
        physical_total += avail
    if physical_total < want_mm:
        return {"feasible": False, "reason": "no_physical_material",
                "available_equity_mm": bal, "physical_available_mm": physical_total,
                "next_action": "权益仍在，但当前没有足够可交付实物，转待协商，不得把额度当已交还"}
    # Single clean cut is the preferred solution.
    for c in candidates:
        if c["available_mm"] >= want_mm + c["kerf_mm"] and bal >= want_mm + c["kerf_mm"]:
            return {"feasible": True, "allocations": [
                {"material_id": c["material_id"], "kind": "segment", "length_mm": want_mm}],
                "equity_cost_mm": want_mm + c["kerf_mm"]}
    # Greedy whole-tail + one cut fallback.
    allocations: list[dict] = []
    remain = want_mm
    cost = 0
    for c in candidates:
        if remain <= 0:
            break
        avail = c["available_mm"]
        if avail >= remain + c["kerf_mm"]:
            allocations.append({"material_id": c["material_id"], "kind": "segment", "length_mm": remain})
            cost += remain + c["kerf_mm"]
            remain = 0
        else:
            allocations.append({"material_id": c["material_id"], "kind": "whole"})
            remain -= avail
            cost += avail
    if remain > 0 or cost > bal:
        return {"feasible": False, "reason": "cannot_form_qualified_segments",
                "available_equity_mm": bal, "next_action": "无法凑出合格交付段，转待协商"}
    return {"feasible": True, "allocations": allocations, "equity_cost_mm": cost}


async def approve_return(db: AsyncSession, return_id: int, actor: User) -> MaterialReturn:
    r = await db.get(MaterialReturn, return_id)
    if r is None:
        raise DomainError("退料单不存在", code="return_not_found")
    if r.status == RET_APPROVED:
        return r
    if r.status not in (RET_DRAFT,):
        raise DomainError(f"退料单状态 {r.status} 不能批准", code="bad_return_status")

    await lock_customers(db, [r.customer_id])
    r = await db.get(MaterialReturn, return_id)
    allocations = (await db.scalars(
        select(ReturnAllocation).where(ReturnAllocation.return_id == r.id)
    )).all()
    if not allocations:
        raise DomainError("请先指定具体可交付的原材或裁切段，不能只凭额度批准退料单",
                          code="no_allocations")

    # Equity check against balance minus OTHER already-approved holds.
    avail_eq = await available_equity(db, r.customer_id, r.material, r.grade, exclude_return_id=r.id)

    # Lock every material in deterministic order and re-validate.
    mat_ids = sorted({a.material_id for a in allocations})
    mats: dict[int, CustomerMaterial] = {}
    for mid in mat_ids:
        mats[mid] = await lock_material(db, mid)

    total_cost = 0
    for a in allocations:
        m = mats[a.material_id]
        if m.status not in ON_HAND_STATUSES:
            raise DomainError(f"实物 {m.tag} 状态为 {m.status}，不是可交付的在库合格材料",
                              code="material_not_deliverable")
        if m.material != r.material or m.grade != r.grade:
            raise DomainError(f"分配实物 {m.tag} 材质/等级与退料权益池不一致", code="grade_mismatch")
        if m.owner_customer_id != r.customer_id and not m.pooled:
            raise DomainError(f"实物 {m.tag} 属逐根隔离料且未入池，不能分配给该客户",
                              code="isolated_material")
        free = m.remaining_length_mm - m.reserved_mm
        if a.kind == "whole":
            if m.reserved_mm != 0:
                raise DomainError(f"原材 {m.tag} 已有其他批准退料预占，不能整根退回",
                                  code="whole_not_exclusive")
            a.length_mm = m.remaining_length_mm
            a.kerf_mm = 0
            a.equity_cost_mm = m.remaining_length_mm
        else:
            if a.length_mm + m.kerf_mm > free:
                raise DomainError(
                    f"原材 {m.tag} 可分配长度不足：需 {a.length_mm + m.kerf_mm}，未占用 {free}",
                    code="allocation_conflict",
                    extra={"material_id": m.id, "tag": m.tag},
                )
            a.kerf_mm = m.kerf_mm
            a.equity_cost_mm = a.length_mm + m.kerf_mm
        if m.remaining_length_mm <= 0:
            raise DomainError(f"原材 {m.tag} 已无剩余长度", code="material_consumed")
        total_cost += a.equity_cost_mm

    if total_cost > avail_eq:
        raise DomainError(
            f"退料权益不足：本单需 {total_cost}mm，当前可用权益仅 {avail_eq}mm"
            f"（已扣除其他已批准退料冻结）",
            code="equity_insufficient", extra={"need_mm": total_cost, "available_equity_mm": avail_eq},
        )

    # Place physical encumbrances.
    for a in allocations:
        m = mats[a.material_id]
        m.reserved_mm += a.equity_cost_mm
        a.status = ALLOC_LOCKED

    r.deliver_length_mm = sum(a.length_mm for a in allocations)
    r.kerf_total_mm = sum(a.kerf_mm for a in allocations)
    r.equity_cost_mm = total_cost
    r.status = RET_APPROVED
    r.approved_at = _now()
    r.approved_by = actor.id
    await audit(db, actor=actor, action="inbound.return.approve", entity="return",
                entity_id=r.id, payload={"code": r.code, "cost_mm": total_cost})
    return r


async def deliver_return(
    db: AsyncSession, return_id: int, actor: User, idempotency_key: str | None = None
) -> dict:
    r = await db.get(MaterialReturn, return_id)
    if r is None:
        raise DomainError("退料单不存在", code="return_not_found")
    if r.status == RET_DELIVERED:
        return {"duplicate": True, "return_id": r.id, "code": r.code,
                "message": "退料单已交还，返回首次结果，不重复扣权益"}
    if idempotency_key and r.idempotency_key == idempotency_key:
        return {"duplicate": True, "return_id": r.id, "code": r.code}
    if r.status != RET_APPROVED:
        raise DomainError("只有已最终批准的具体退料单才能裁切/交还", code="not_approved")

    await lock_customers(db, [r.customer_id])
    allocations = (await db.scalars(
        select(ReturnAllocation).where(ReturnAllocation.return_id == r.id)
    )).all()
    mat_ids = sorted({a.material_id for a in allocations})
    mats = {mid: await lock_material(db, mid) for mid in mat_ids}

    delivered_segments = []
    for a in allocations:
        m = mats[a.material_id]
        # Release the approval encumbrance then post the real physical removal.
        m.reserved_mm -= a.equity_cost_mm
        if a.kind == "whole":
            m.remaining_length_mm -= a.equity_cost_mm
            m.status = MAT_RETURNED
            a.status = ALLOC_DELIVERED
        else:
            # Real cut at the material's current head cursor; guard defects.
            start = m.cursor_mm
            end = start + a.length_mm
            zone = overlap_defect(start, end, m.defect_zones)
            if zone is not None:
                # Re-raise: keep encumbrance as-is? We already released it above.
                # Re-add to preserve approved encumbrance until re-allocation.
                m.reserved_mm += a.equity_cost_mm
                raise DomainError(
                    f"退料裁切区域 {start}-{end}mm 与缺陷区重叠，无法按此交付；请重新分配或转待协商",
                    code="defect_zone_violation", extra={"zone": zone},
                )
            m.cursor_mm = end + m.kerf_mm
            m.remaining_length_mm -= a.equity_cost_mm
            if m.remaining_length_mm <= 0:
                m.status = MAT_CONSUMED
                m.remaining_length_mm = 0
            else:
                m.status = MAT_PARTIAL
            seg_tag = f"{r.code}-S{a.id}"
            seg = CustomerMaterial(
                tag=seg_tag,
                receipt_id=m.receipt_id,
                customer_id=r.customer_id,
                owner_customer_id=r.customer_id,
                material=m.material,
                grade=m.grade,
                nominal_length_mm=a.length_mm,
                measured_length_mm=a.length_mm,
                original_length_mm=a.length_mm,
                remaining_length_mm=a.length_mm,
                status=MAT_DELIVERED,
                kind="return_segment",
                parent_material_id=m.id,
                return_order_id=r.id,
                location="已交付客户",
                note=f"退料单 {r.code} 从 {m.tag} 裁出",
            )
            db.add(seg)
            await db.flush()
            a.produced_material_id = seg.id
            a.status = ALLOC_DELIVERED
            delivered_segments.append({"tag": seg.tag, "length_mm": a.length_mm})

        # Equity is deducted ONLY at real hand-over, including the NEW kerf.
        await post_entry(
            db, customer_id=r.customer_id, material=r.material, grade=r.grade,
            delta=-a.length_mm, entry_type=EQ_RETURN, actor=actor,
            idem=f"ret:{r.id}:alloc:{a.id}:len", return_id=r.id,
            memo=f"退料交付净段 {a.length_mm}mm（{r.code}）",
        )
        if a.kerf_mm:
            await post_entry(
                db, customer_id=r.customer_id, material=r.material, grade=r.grade,
                delta=-a.kerf_mm, entry_type=EQ_RETURN_KERF, actor=actor,
                idem=f"ret:{r.id}:alloc:{a.id}:kerf", return_id=r.id,
                memo=f"退料裁取新增锯缝 {a.kerf_mm}mm，由领取人权益承担",
            )

    r.status = RET_DELIVERED
    r.delivered_at = _now()
    r.delivered_by = actor.id
    r.received_by_customer = True
    if idempotency_key:
        r.idempotency_key = idempotency_key
    await audit(db, actor=actor, action="inbound.return.deliver", entity="return",
                entity_id=r.id, payload={"code": r.code, "cost_mm": r.equity_cost_mm})
    bal = await equity_balance(db, r.customer_id, r.material, r.grade)
    return {"duplicate": False, "code": r.code, "equity_deducted_mm": r.equity_cost_mm,
            "balance_after_mm": bal, "segments": delivered_segments}


async def negotiate_return(db: AsyncSession, return_id: int, reason: str, actor: User) -> MaterialReturn:
    r = await db.get(MaterialReturn, return_id)
    if r is None:
        raise DomainError("退料单不存在", code="return_not_found")
    if r.status == RET_APPROVED:
        # Release physical encumbrances.
        allocs = (await db.scalars(select(ReturnAllocation).where(ReturnAllocation.return_id == r.id))).all()
        for a in allocs:
            m = await lock_material(db, a.material_id)
            m.reserved_mm = max(0, m.reserved_mm - a.equity_cost_mm)
            a.status = ALLOC_CANCELLED
    r.status = RET_NEGOTIATION
    r.negotiation_reason = reason or "无法立即按权益分出合格实物"
    await audit(db, actor=actor, action="inbound.return.negotiate", entity="return",
                entity_id=r.id, payload={"reason": r.negotiation_reason})
    return r


async def cancel_return(db: AsyncSession, return_id: int, actor: User, reason: str = "") -> MaterialReturn:
    r = await db.get(MaterialReturn, return_id)
    if r is None:
        raise DomainError("退料单不存在", code="return_not_found")
    if r.status == RET_DELIVERED:
        raise DomainError("已交还的退料单不能取消", code="already_delivered")
    if r.status == RET_APPROVED:
        allocs = (await db.scalars(select(ReturnAllocation).where(ReturnAllocation.return_id == r.id))).all()
        for a in allocs:
            m = await lock_material(db, a.material_id)
            m.reserved_mm = max(0, m.reserved_mm - a.equity_cost_mm)
            a.status = ALLOC_CANCELLED
    r.status = RET_CANCELLED
    r.reason = (r.reason + " | 取消:" + reason).strip(" |")
    return r


# ---------------------------------------------------------------------- compensation


async def file_compensation(
    db: AsyncSession,
    *,
    customer_id: int,
    actor: User,
    incident_type: str = INCIDENT_LOST,
    material_id: int | None = None,
    affected_equity_mm: int | None = None,
    description: str = "",
    grade_to: str | None = None,
) -> CompensationCase:
    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise DomainError("客户不存在", code="customer_not_found")
    m = await db.get(CustomerMaterial, material_id) if material_id else None
    material_name = m.material if m else "Q235方钢"
    grade = m.grade if m else "A"
    ref = m.tag if m else ""
    receipt_id = m.receipt_id if m else None

    await lock_customers(db, [customer_id])
    if m is not None:
        m = await lock_material(db, material_id)

    affected = int(affected_equity_mm if affected_equity_mm is not None
                   else (m.remaining_length_mm if m else 0))
    if affected <= 0:
        raise DomainError("受影响权益长度必须为正", code="bad_affected")
    bal = await equity_balance(db, customer_id, material_name, grade)
    if affected > bal:
        raise DomainError(
            f"受影响权益 {affected}mm 超过该客户 {material_name}/{grade} 权益余额 {bal}mm",
            code="affected_exceeds_equity", extra={"balance_mm": bal},
        )

    if incident_type == INCIDENT_LOST and m is not None:
        m.status = MAT_LOST  # excluded from on-hand physical total
    elif incident_type == "degraded" and m is not None:
        m.status = MAT_DOWNGRADED
        if grade_to:
            m.grade = grade_to  # physical relabel; case records affected equity
    elif incident_type == "hidden_defect" and m is not None:
        # Hidden defect itself does not remove mm; it is recorded + case filed.
        pass

    case = CompensationCase(
        code=await next_code(db, CompensationCase, "COMP"),
        customer_id=customer_id,
        material_id=material_id,
        receipt_id=receipt_id,
        incident_type=incident_type,
        status=COMP_OPEN,
        material_ref=ref,
        material=material_name,
        grade=grade,
        grade_to=grade_to,
        affected_equity_mm=affected,
        description=description,
        created_by=actor.id,
    )
    db.add(case)
    await db.flush()
    await audit(db, actor=actor, action="inbound.compensation.file", entity="compensation_case",
                entity_id=case.id, payload={"code": case.code, "affected_mm": affected,
                                            "type": incident_type})
    return case


async def add_material_defect(
    db: AsyncSession, material_id: int, zones: list[dict], actor: User, note: str = ""
) -> CustomerMaterial:
    m = await lock_material(db, material_id)
    if m is None:
        raise DomainError("来料实物不存在", code="material_not_found")
    existing = list(m.defect_zones or [])
    for z in zones:
        existing.append({"start_mm": int(z["start_mm"]), "end_mm": int(z["end_mm"]),
                         "reason": z.get("reason", "隐蔽缺陷")})
    m.defect_zones = existing
    if note:
        m.note = (m.note + " | 探伤:" + note).strip(" |")
    await audit(db, actor=actor, action="inbound.material.defect", entity="material",
                entity_id=m.id, payload={"zones": zones})
    return m


async def resolve_compensation(
    db: AsyncSession,
    case_id: int,
    actor: User,
    *,
    resolution_type: str,
    compensate_mm: int | None = None,
    amount_cents: int = 0,
    note: str = "",
) -> CompensationCase:
    case = await db.get(CompensationCase, case_id)
    if case is None:
        raise DomainError("补偿案件不存在", code="case_not_found")
    if case.status == COMP_DONE:
        return case
    await lock_customers(db, [case.customer_id])

    affected = case.affected_equity_mm
    if resolution_type == "cash_settle":
        # Extinguish the affected mm equity against the cash settlement.
        await post_entry(
            db, customer_id=case.customer_id, material=case.material, grade=case.grade,
            delta=-affected, entry_type=EQ_WRITEOFF, actor=actor,
            idem=f"comp:{case.id}:writeoff", compensation_id=case.id,
            memo=f"补偿案件 {case.code} 现金理赔，核销受影响权益 {affected}mm",
        )
        case.resolution_type = "cash_settle"
        case.amount_cents = int(amount_cents or 0)
    elif resolution_type == "replace_material":
        m_len = int(compensate_mm or affected)
        # Replacement physical bar backs the continuing equity claim; only post
        # an equity delta if replacement length differs from affected equity.
        tag = f"COMP-{case.code}"
        repl = CustomerMaterial(
            tag=tag, customer_id=case.customer_id, owner_customer_id=case.customer_id,
            material=case.material, grade=case.grade, nominal_length_mm=m_len,
            measured_length_mm=m_len, original_length_mm=m_len, remaining_length_mm=m_len,
            status=MAT_IN_STOCK, location="来料区(补偿补料)", note=f"补偿案件 {case.code} 补料",
        )
        db.add(repl)
        await db.flush()
        diff = m_len - affected
        if diff > 0:
            await post_entry(
                db, customer_id=case.customer_id, material=case.material, grade=case.grade,
                delta=diff, entry_type=EQ_COMP_IN, actor=actor,
                idem=f"comp:{case.id}:in", compensation_id=case.id,
                memo=f"补偿补料 {m_len}mm 大于受影响 {affected}mm，差额入账",
            )
        elif diff < 0:
            await post_entry(
                db, customer_id=case.customer_id, material=case.material, grade=case.grade,
                delta=diff, entry_type=EQ_WRITEOFF, actor=actor,
                idem=f"comp:{case.id}:short", compensation_id=case.id,
                memo=f"补偿补料短少 {-diff}mm，核销该部分权益",
            )
        case.resolution_type = "replace_material"
        case.compensate_mm = m_len
    else:
        raise DomainError("未知补偿处理方式", code="bad_resolution")

    case.status = COMP_DONE
    case.resolved_at = _now()
    case.resolved_by = actor.id
    case.resolution_note = note
    await audit(db, actor=actor, action="inbound.compensation.resolve", entity="compensation_case",
                entity_id=case.id, payload={"type": resolution_type})
    return case


# ----------------------------------------------------------------------- reconcile


async def reconciliation(db: AsyncSession) -> dict:
    """Prove ownership / equity / physical materials stay consistent.

    Core mm identity per material (all grades):
        equity == on_hand_remaining + open_lost_claim
    """
    customers = (await db.scalars(select(Customer))).all()
    pools: dict[tuple, dict] = {}

    def pool(material, grade):
        k = (material, grade)
        return pools.setdefault(k, {"material": material, "grade": grade, "equity_mm": 0,
                                    "held_mm": 0, "available_mm": 0})

    entries = (await db.scalars(select(EquityEntry))).all()
    for e in entries:
        p = pool(e.material, e.grade)
        p["equity_mm"] += e.delta_mm
    approved = (await db.scalars(select(MaterialReturn).where(MaterialReturn.status == RET_APPROVED))).all()
    for r in approved:
        p = pool(r.material, r.grade)
        p["held_mm"] += r.equity_cost_mm
    for p in pools.values():
        p["available_mm"] = p["equity_mm"] - p["held_mm"]

    mats = (await db.scalars(select(CustomerMaterial))).all()
    physical_by_material: dict[str, int] = {}
    physical_by_pool: dict[tuple, int] = {}
    for m in mats:
        if m.status in ON_HAND_STATUSES:
            physical_by_material[m.material] = physical_by_material.get(m.material, 0) + m.remaining_length_mm
            physical_by_pool[(m.material, m.grade)] = physical_by_pool.get((m.material, m.grade), 0) + m.remaining_length_mm

    # Equity total per material (grade-agnostic).
    equity_by_material: dict[str, int] = {}
    for (material, _grade), p in pools.items():
        equity_by_material[material] = equity_by_material.get(material, 0) + p["equity_mm"]

    open_lost = (await db.scalars(
        select(CompensationCase).where(
            CompensationCase.incident_type == INCIDENT_LOST,
            CompensationCase.status.in_([COMP_OPEN, "assessed", "approved"]),
        )
    )).all()
    lost_claim_by_material: dict[str, int] = {}
    for c in open_lost:
        lost_claim_by_material[c.material] = lost_claim_by_material.get(c.material, 0) + c.affected_equity_mm

    materials_out = []
    overall_balanced = True
    for material in sorted(set(equity_by_material) | set(physical_by_material) | set(lost_claim_by_material)):
        eq = equity_by_material.get(material, 0)
        phys = physical_by_material.get(material, 0)
        claim = lost_claim_by_material.get(material, 0)
        balanced = eq == phys + claim
        overall_balanced = overall_balanced and balanced
        materials_out.append({
            "material": material,
            "equity_mm": eq,
            "physical_on_hand_mm": phys,
            "open_lost_claim_mm": claim,
            "difference_mm": eq - phys - claim,
            "balanced": balanced,
        })

    total_equity = sum(equity_by_material.values())
    total_physical = sum(physical_by_material.values())
    total_lost_claim = sum(lost_claim_by_material.values())
    return {
        "balanced": overall_balanced,
        "identity": "Σ权益 = Σ在库实物剩余 + 未结丢失索赔权益",
        "total_equity_mm": total_equity,
        "total_physical_on_hand_mm": total_physical,
        "total_open_lost_claim_mm": total_lost_claim,
        "total_available_equity_mm": total_equity - sum(p["held_mm"] for p in pools.values()),
        "total_held_return_mm": sum(p["held_mm"] for p in pools.values()),
        "materials": materials_out,
        "grade_pools": sorted(pools.values(), key=lambda p: (p["material"], p["grade"])),
        "customer_count": len(customers),
    }


# ------------------------------------------------------------------ A/B worked demo


async def load_demo_ab(db: AsyncSession, actor: User | None) -> dict:
    """Build the brief's A/B common-pool worked example (post-cut state)."""
    a = await db.scalar(select(Customer).where(Customer.code == "CUST-A"))
    b = await db.scalar(select(Customer).where(Customer.code == "CUST-B"))
    if a is None or b is None:
        await ensure_demo_customers(db)
        a = await db.scalar(select(Customer).where(Customer.code == "CUST-A"))
        b = await db.scalar(select(Customer).where(Customer.code == "CUST-B"))

    existing = await db.scalar(select(MaterialReceipt).where(MaterialReceipt.scan_code == "DEMO-AB-A"))
    if existing is not None:
        return {"already_loaded": True, "receipt_id": existing.id}

    rc, _ = await create_receipt(
        db, customer_id=a.id, actor=actor, grade="A", scan_code="DEMO-AB-A",
        code="RC-DEMO-A", items=[{"tag": "DEMO-A-6000", "measured_length_mm": 6000, "grade": "A"}],
        note="题样 A 来料",
    )
    rc_b, _ = await create_receipt(
        db, customer_id=b.id, actor=actor, grade="A", scan_code="DEMO-AB-B",
        code="RC-DEMO-B", items=[{"tag": "DEMO-B-6000", "measured_length_mm": 6000, "grade": "A"}],
        note="题样 B 来料",
    )
    await confirm_receipt(db, rc.id, actor)
    await confirm_receipt(db, rc_b.id, actor)

    await create_authorization(db, customer_id=a.id, actor=actor, active=True, grade="A", pool_existing=True)
    await create_authorization(db, customer_id=b.id, actor=actor, active=True, grade="A", pool_existing=True)

    so_a = await create_service_order(db, customer_id=a.id, actor=actor, project_code="DEMO-PROJ",
                                      material="Q235方钢", grade="A", items=[{"length_mm": 2400}])
    so_b = await create_service_order(db, customer_id=b.id, actor=actor, project_code="DEMO-PROJ",
                                      material="Q235方钢", grade="A", items=[{"length_mm": 3400}])
    ma = await db.scalar(select(CustomerMaterial).where(CustomerMaterial.tag == "DEMO-A-6000"))
    # Cut BOTH pieces from A's bar to demonstrate common-pool substitution.
    r1 = await execute_processing(db, order_id=so_a.id, material_id=ma.id, length_mm=2400,
                                  idempotency_key="DEMO-AB-P1", actor=actor)
    r2 = await execute_processing(db, order_id=so_b.id, material_id=ma.id, length_mm=3400,
                                  idempotency_key="DEMO-AB-P2", actor=actor)
    bal_a = await equity_balance(db, a.id, "Q235方钢", "A")
    bal_b = await equity_balance(db, b.id, "Q235方钢", "A")
    mb = await db.scalar(select(CustomerMaterial).where(CustomerMaterial.tag == "DEMO-B-6000"))
    return {
        "already_loaded": False,
        "balances": {"A": bal_a, "B": bal_b, "sum": bal_a + bal_b},
        "physical": {"DEMO-A-6000_remaining": ma.remaining_length_mm,
                     "DEMO-B-6000_remaining": mb.remaining_length_mm},
        "processings": [r1, r2],
    }
