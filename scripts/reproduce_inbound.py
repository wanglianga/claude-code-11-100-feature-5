#!/usr/bin/env python3
"""Reproduce the customer-supplied-material ownership example end to end.

It drives the LIVE API (start the stack first with ./scripts/run_local.sh or
docker compose up) and verifies the brief's exact millimetre invariants:

  A,B each supply one 6000mm grade-A bar (5mm kerf, borne by each customer).
  Common pool, both pieces cut from A's bar:
      A equity 3595, B equity 2595, sum 6190 == physical 190 + 6000
      B's 3405 substitution moves B->A once (no double debit).
  Then A cuts a 3590 return segment out of B's intact 6000 bar:
      new kerf 5 -> A spends exactly 3595 -> A = 0
      B bar becomes 2405; 2405 + the original 190 == B equity 2595.

Unique tags/keys per run make the script safely repeatable.
"""
from __future__ import annotations

import os
import secrets
import sys

import httpx

B = os.environ.get("CUTPLAN_API", "http://127.0.0.1:8000/api")
OK = "\033[32m✓\033[0m"
BAD = "\033[31m✗\033[0m"


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {OK if cond else BAD} {name}" + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        raise SystemExit(f"FAILED: {name} {detail}")


def login(u: str, p: str) -> str:
    r = httpx.post(f"{B}/auth/login", json={"username": u, "password": p}, timeout=30)
    r.raise_for_status()
    return r.json()["token"]


pl = login("planner", "planner123")
pa = login("customera", "cust123")
pb = login("customerb", "cust123")
H = {"Authorization": f"Bearer {pl}"}
HA = {"Authorization": f"Bearer {pa}"}
HB = {"Authorization": f"Bearer {pb}"}
sfx = secrets.token_hex(2).upper()

customers = httpx.get(f"{B}/inbound/customers", headers=H, timeout=30).json()["customers"]
cid = {c["code"]: c["id"] for c in customers}
A, BID = cid["CUST-A"], cid["CUST-B"]


def receive(customer_id: int, tag: str) -> int:
    r = httpx.post(f"{B}/inbound/receipts", headers=H, timeout=30, json={
        "customer_id": customer_id, "grade": "A", "scan_code": f"SCAN-{tag}",
        "items": [{"tag": tag, "measured_length_mm": 6000, "grade": "A"}],
    })
    r.raise_for_status()
    rc = r.json()["receipt"]
    c = httpx.post(f"{B}/inbound/receipts/{rc['id']}/confirm", headers=H, json={}, timeout=30)
    c.raise_for_status()
    return rc["items"][0]["id"]


def balance(customer_id: int) -> int:
    d = httpx.get(f"{B}/inbound/customers/{customer_id}", headers=H, timeout=30).json()
    return next(p["balance_mm"] for p in d["pools"] if p["grade"] == "A")


print("1) 收货 + 客户确认两根 6000 同级来料")
ma = receive(A, f"RB-A-{sfx}")
mb = receive(BID, f"RB-B-{sfx}")
check("初始 A/B 权益各 6000", balance(A) == 6000 and balance(BID) == 6000)

print("2) 客户本人签署双向共同加工/代用授权")
for h in (HA, HB):
    r = httpx.post(f"{B}/my/authorizations", headers=h, timeout=30,
                   json={"grade": "A", "pool_existing": True})
    r.raise_for_status()

print("3) 下服务订单并把两件都从 A 原材切出")
def order(customer_id: int, length: int) -> int:
    r = httpx.post(f"{B}/inbound/service-orders", headers=H, timeout=30, json={
        "customer_id": customer_id, "project_code": f"RB-{sfx}", "grade": "A",
        "material": "Q235方钢", "items": [{"length_mm": length}],
    })
    r.raise_for_status()
    return r.json()["id"]


def cut(oid: int, mid: int, length: int, key: str):
    return httpx.post(f"{B}/inbound/processings", headers=H, timeout=30, json={
        "service_order_id": oid, "material_id": mid, "length_mm": length, "idempotency_key": key,
    })


oa, ob = order(A, 2400), order(BID, 3400)
r1 = cut(oa, ma, 2400, f"RB-{sfx}-1"); r1.raise_for_status()
r2 = cut(ob, ma, 3400, f"RB-{sfx}-2"); r2.raise_for_status()
check("B 件为代用", r2.json()["is_substitution"] is True)

check("A 剩余权益 3595", balance(A) == 3595, str(balance(A)))
check("B 剩余权益 2595", balance(BID) == 2595, str(balance(BID)))
check("权益合计 6190", balance(A) + balance(BID) == 6190)

mats = {m["id"]: m for m in httpx.get(f"{B}/inbound/materials", headers=H, timeout=30).json()["materials"]}
check("A 原材实物余 190", mats[ma]["remaining_length_mm"] == 190)
check("B 原材完整 6000", mats[mb]["remaining_length_mm"] == 6000)

# B must have exactly one -3405 posting and no generic consume debit.
bd = httpx.get(f"{B}/inbound/customers/{BID}", headers=H, timeout=30).json()
b3405 = [e for e in bd["entries"] if e["delta_mm"] == -3405]
check("B 仅一次 -3405（代用消耗与权益移转同一次结转）",
      len(b3405) == 1 and b3405[0]["entry_type"] == "substitution_transfer_out")
check("B 没有重复的 consume 借记", not any(e["entry_type"] == "consume" for e in bd["entries"]))

rec = httpx.get(f"{B}/inbound/reconciliation", headers=H, timeout=30).json()
check("账实对账平衡", rec["balanced"], str(rec))

print("4) A 从 B 的完整 6000 根裁 3590 退料（新锯缝 5）")
rt = httpx.post(f"{B}/inbound/returns", headers=H, timeout=30, json={
    "customer_id": A, "requested_mm": 3590, "grade": "A"}).json()
rid = rt["id"]
httpx.post(f"{B}/inbound/returns/{rid}/allocations", headers=H, timeout=30,
           json={"allocations": [{"material_id": mb, "kind": "segment", "length_mm": 3590}]})
ap = httpx.post(f"{B}/inbound/returns/{rid}/approve", headers=H, timeout=30).json()
check("批准的退料权益成本 3595", ap["equity_cost_mm"] == 3595)
check("批准后、裁切前 returned_net_mm 仍为 0（不得显示已交还）", ap["returned_net_mm"] == 0)
mb_after_approve = next(m for m in httpx.get(f"{B}/inbound/materials", headers=H).json()["materials"] if m["id"] == mb)
check("批准只预占：B 根实物仍 6000、预占 3595",
      mb_after_approve["remaining_length_mm"] == 6000 and mb_after_approve["reserved_mm"] == 3595)

dv = httpx.post(f"{B}/inbound/returns/{rid}/deliver", headers=H, timeout=30, json={}).json()
check("真实交还后 A 权益为 0", dv["balance_after_mm"] == 0, str(dv.get("balance_after_mm")))
check("A 权益已扣到 0", balance(A) == 0)
mats = {m["id"]: m for m in httpx.get(f"{B}/inbound/materials", headers=H).json()["materials"]}
check("B 长料裁后余 2405", mats[mb]["remaining_length_mm"] == 2405)
check("原 190 仍在", mats[ma]["remaining_length_mm"] == 190)
check("2405 + 190 == B 权益 2595", 2405 + 190 == balance(BID) == 2595)
rec2 = httpx.get(f"{B}/inbound/reconciliation", headers=H, timeout=30).json()
check("退料后账实仍平衡", rec2["balanced"], str(rec2))

print("\nALL INBOUND CHECKS PASSED")
