"""End-to-end ownership / equity scenarios for customer-supplied material.

These tests drive the real HTTP API against PostgreSQL and assert the brief's
exact A/B numbers, length conservation, the single-transfer substitution
posting, and the six adversarial verification scenarios:

* same bar claimed concurrently,
* authorization revoked before cutting,
* whole-bar return,
* hidden defect discovered after receipt,
* duplicate receipt scan,
* return that cannot be physically divided -> negotiation.
"""
from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.asyncio


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


KERF = 5


# --------------------------------------------------------------------------- helpers


async def customer_token(client, who: str = "a") -> str:
    username, pwd = ("customera", "cust123") if who == "a" else ("customerb", "cust123")
    r = await client.post("/api/auth/login", json={"username": username, "password": pwd})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def customer_codes(client, tokens) -> dict:
    r = await client.get("/api/inbound/customers", headers=H(tokens["planner"]))
    assert r.status_code == 200, r.text
    return {c["code"]: c["id"] for c in r.json()["customers"]}


async def make_customer_login(client, tokens, code: str, username: str) -> tuple[int, str]:
    r = await client.post(
        "/api/inbound/customers",
        headers=H(tokens["planner"]),
        json={"code": code, "name": code, "username": username, "password": "cust123"},
    )
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    lg = await client.post("/api/auth/login", json={"username": username, "password": "cust123"})
    assert lg.status_code == 200, lg.text
    return cid, lg.json()["token"]


async def receive_bar(
    client, tokens, cid: int, tag: str, length: int = 6000, grade: str = "A",
    confirm: bool = True, allowed_projects=None, scan_code: str | None = None,
) -> dict:
    body = {
        "customer_id": cid, "grade": grade,
        "scan_code": scan_code or f"SCAN-{tag}",
        "items": [{"tag": tag, "measured_length_mm": length, "grade": grade}],
    }
    if allowed_projects is not None:
        body["allowed_project_codes"] = allowed_projects
    r = await client.post("/api/inbound/receipts", headers=H(tokens["planner"]), json=body)
    assert r.status_code == 200, r.text
    rc = r.json()["receipt"]
    if confirm:
        c = await client.post(f"/api/inbound/receipts/{rc['id']}/confirm",
                              headers=H(tokens["planner"]), json={})
        assert c.status_code == 200, c.text
    return rc


async def make_auth(client, ctoken: str, grade: str = "A", **extra):
    body = {"grade": grade, "pool_existing": True}
    body.update(extra)
    r = await client.post("/api/my/authorizations", headers=H(ctoken), json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def make_order(client, tokens, cid: int, length: int, project: str = "PRJ-1",
                     grade: str = "A", qty: int = 1) -> int:
    r = await client.post(
        "/api/inbound/service-orders", headers=H(tokens["planner"]),
        json={"customer_id": cid, "project_code": project, "grade": grade,
              "items": [{"length_mm": length, "quantity": qty}]},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def cut(client, tokens, order_id: int, mat_id: int, length: int, key: str):
    return await client.post(
        "/api/inbound/processings", headers=H(tokens["planner"]),
        json={"service_order_id": order_id, "material_id": mat_id,
              "length_mm": length, "idempotency_key": key},
    )


async def pool_balance(client, tokens, cid: int, grade: str = "A") -> int:
    r = await client.get(f"/api/inbound/customers/{cid}", headers=H(tokens["planner"]))
    assert r.status_code == 200, r.text
    for p in r.json()["pools"]:
        if p["grade"] == grade:
            return p["balance_mm"]
    return 0


async def reconciliation(client, tokens) -> dict:
    r = await client.get("/api/inbound/reconciliation", headers=H(tokens["planner"]))
    assert r.status_code == 200, r.text
    return r.json()


def mat_id(rc: dict) -> int:
    return rc["items"][0]["id"]


# ============================================================ worked A/B numbers


async def test_ab_isolated_remnants_and_balances(client, tokens):
    ids = await customer_codes(client, tokens)
    a, b = ids["CUST-A"], ids["CUST-B"]
    rc_a = await receive_bar(client, tokens, a, "ISO-A-6000")
    rc_b = await receive_bar(client, tokens, b, "ISO-B-6000")

    oa = await make_order(client, tokens, a, 2400)
    ob = await make_order(client, tokens, b, 3400)
    r1 = await cut(client, tokens, oa, mat_id(rc_a), 2400, "ISO-P1")
    r2 = await cut(client, tokens, ob, mat_id(rc_b), 3400, "ISO-P2")
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["is_substitution"] is False

    assert await pool_balance(client, tokens, a) == 6000 - 2400 - KERF      # 3595
    assert await pool_balance(client, tokens, b) == 6000 - 3400 - KERF      # 2595

    mats = (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
    ta = next(m for m in mats if m["tag"] == "ISO-A-6000")
    tb = next(m for m in mats if m["tag"] == "ISO-B-6000")
    assert ta["remaining_length_mm"] == 3595
    assert tb["remaining_length_mm"] == 2595
    assert ta["custody_mode"] == "isolated"

    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec
    assert rec["total_equity_mm"] == 6190
    assert rec["total_physical_on_hand_mm"] == 6190


async def test_ab_common_pool_single_transfer_posting(client, tokens):
    ids = await customer_codes(client, tokens)
    a, b = ids["CUST-A"], ids["CUST-B"]
    rc_a = await receive_bar(client, tokens, a, "POOL-A-6000")
    rc_b = await receive_bar(client, tokens, b, "POOL-B-6000")
    ta_tok = await customer_token(client, "a")
    tb_tok = await customer_token(client, "b")
    await make_auth(client, ta_tok)
    await make_auth(client, tb_tok)

    oa = await make_order(client, tokens, a, 2400, project="POOL-PRJ")
    ob = await make_order(client, tokens, b, 3400, project="POOL-PRJ")
    # Both pieces are cut from A's bar.
    r1 = await cut(client, tokens, oa, mat_id(rc_a), 2400, "POOL-P1")
    r2 = await cut(client, tokens, ob, mat_id(rc_a), 3400, "POOL-P2")
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r2.json()["is_substitution"] is True

    # Brief's exact equity outcome.
    assert await pool_balance(client, tokens, a) == 3595
    assert await pool_balance(client, tokens, b) == 2595
    assert await pool_balance(client, tokens, a) + await pool_balance(client, tokens, b) == 6190

    mats = (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
    ma = next(m for m in mats if m["tag"] == "POOL-A-6000")
    mb = next(m for m in mats if m["tag"] == "POOL-B-6000")
    assert ma["remaining_length_mm"] == 190          # 6000 - 5810
    assert mb["remaining_length_mm"] == 6000          # untouched full bar

    # B is charged exactly once for 3405 via the substitution transfer leg.
    bd = (await client.get(f"/api/inbound/customers/{b}", headers=H(tokens["planner"]))).json()
    b_deltas = [(e["entry_type"], e["delta_mm"]) for e in bd["entries"]]
    assert ("substitution_transfer_out", -3405) in b_deltas
    assert not any(t == "consume" for t, _ in b_deltas), "B must not get a second generic consume debit"
    neg_3405 = [d for t, d in b_deltas if d == -3405]
    assert len(neg_3405) == 1, neg_3405

    ad = (await client.get(f"/api/inbound/customers/{a}", headers=H(tokens["planner"]))).json()
    a_types = [e["entry_type"] for e in ad["entries"]]
    assert "substitution_transfer_in" in a_types and "consume" in a_types

    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec

    # Customer B can trace that its delivered piece came from A's bar.
    ov = (await client.get("/api/my/overview", headers=H(tb_tok))).json()
    sub = [p for p in ov["processings"] if p["is_substitution"]]
    assert sub and sub[0]["material_tag"] == "POOL-A-6000"
    assert sub[0]["material_owner_name"]


# ============================================================ authorization gates


async def test_unauthorized_mixing_is_refused_and_staff_cannot_consent(client, tokens):
    ids = await customer_codes(client, tokens)
    a, b = ids["CUST-A"], ids["CUST-B"]
    rc_a = await receive_bar(client, tokens, a, "GATE-A-6000")
    await receive_bar(client, tokens, b, "GATE-B-6000")
    ob = await make_order(client, tokens, b, 3400)

    # No authorization at all + isolated bar -> refused.
    r = await cut(client, tokens, ob, mat_id(rc_a), 3400, "GATE-1")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "isolated_material"
    assert await pool_balance(client, tokens, b) == 6000

    # Only A consents; B has not -> no mutual authorization.
    ta = await customer_token(client, "a")
    await make_auth(client, ta)  # pools A's bar
    r2 = await cut(client, tokens, ob, mat_id(rc_a), 3400, "GATE-2")
    assert r2.status_code == 409, r2.text
    assert r2.json()["detail"]["code"] == "substitution_not_authorized"
    assert await pool_balance(client, tokens, a) == 6000  # nothing moved

    # Staff-created authorization is only a pending invitation.
    inv = await client.post("/api/inbound/authorizations", headers=H(tokens["planner"]),
                            json={"customer_id": b, "grade": "A"})
    assert inv.status_code == 200
    assert inv.json()["status"] == "pending"
    # Staff cannot use the customer-only consent endpoint.
    mine = await client.get("/api/my/overview", headers=H(tokens["planner"]))
    assert mine.status_code == 403


async def test_revoke_before_cut_blocks_new_only(client, tokens):
    ids = await customer_codes(client, tokens)
    a, b = ids["CUST-A"], ids["CUST-B"]
    rc_a = await receive_bar(client, tokens, a, "REV-A-6000")
    await receive_bar(client, tokens, b, "REV-B-6000")
    ta = await customer_token(client, "a")
    tb = await customer_token(client, "b")
    await make_auth(client, ta)
    b_auth = await make_auth(client, tb)

    # The brief's full post-cut state: A's own 2400 then B's 3400, both from A bar.
    oa = await make_order(client, tokens, a, 2400, project="REV-PRJ")
    ob = await make_order(client, tokens, b, 3400, project="REV-PRJ")
    ok_a = await cut(client, tokens, oa, mat_id(rc_a), 2400, "REV-A-OK")
    assert ok_a.status_code == 200, ok_a.text
    ok = await cut(client, tokens, ob, mat_id(rc_a), 3400, "REV-OK")
    assert ok.status_code == 200, ok.text
    assert await pool_balance(client, tokens, a) == 3595
    assert await pool_balance(client, tokens, b) == 2595

    # B revokes before the next cut.
    rv = await client.post(f"/api/my/authorizations/{b_auth['id']}/revoke",
                            headers=H(tb), json={"reason": "客户收回代用"})
    assert rv.status_code == 200, rv.text
    assert rv.json()["status"] == "revoked"

    ob2 = await make_order(client, tokens, b, 100, project="REV-PRJ2")
    blocked = await cut(client, tokens, ob2, mat_id(rc_a), 100, "REV-BLOCKED")
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "authorization_revoked"

    # New cut posted nothing; prior transfer / balances are preserved.
    assert await pool_balance(client, tokens, a) == 3595
    assert await pool_balance(client, tokens, b) == 2595
    ma = next(m for m in (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
              if m["tag"] == "REV-A-6000")
    assert ma["remaining_length_mm"] == 190  # unchanged by refused cut


# ============================================================ concurrency / scans


async def test_concurrent_claims_on_same_bar(client, tokens):
    cid, _ = await make_customer_login(client, tokens, "C-CONC", "conccust")
    rc = await receive_bar(client, tokens, cid, "CONC-6000")
    oid = await make_order(client, tokens, cid, 4000, qty=2)

    async def one(key):
        return await cut(client, tokens, oid, mat_id(rc), 4000, key)

    resps = await asyncio.gather(one("CONC-K1"), one("CONC-K2"))
    codes = [r.status_code for r in resps]
    assert sorted(codes) == [200, 409], [(r.status_code, r.text[:200]) for r in resps]
    bad = next(r for r in resps if r.status_code == 409)
    assert bad.json()["detail"]["code"] == "insufficient_material"

    # Exactly one 4005mm consumption; physical + equity agree.
    assert await pool_balance(client, tokens, cid) == 1995
    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec
    procs = (await client.get("/api/inbound/processings", headers=H(tokens["planner"]))).json()["processings"]
    assert len([p for p in procs if p["material_tag"] == "CONC-6000"]) == 1


async def test_duplicate_receipt_scan_and_resubmit_no_double_equity(client, tokens):
    ids = await customer_codes(client, tokens)
    a = ids["CUST-A"]
    rc = await receive_bar(client, tokens, a, "DUP-6000", confirm=False, scan_code="DUP-BARCODE")

    s1 = await client.post("/api/inbound/receipts/scan", headers=H(tokens["picker"]),
                           json={"scan_code": "DUP-BARCODE"})
    s2 = await client.post("/api/inbound/receipts/scan", headers=H(tokens["picker"]),
                           json={"scan_code": "DUP-BARCODE"})
    assert s1.status_code == s2.status_code == 200
    assert s1.json()["receipt_id"] == s2.json()["receipt_id"] == rc["id"]
    assert s2.json()["duplicate"] is True

    # Re-submitting the same barcode also returns the original, not a new note.
    again = await client.post(
        "/api/inbound/receipts", headers=H(tokens["planner"]),
        json={"customer_id": a, "scan_code": "DUP-BARCODE",
              "items": [{"tag": "DUP-6000", "measured_length_mm": 6000}]},
    )
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["receipt"]["id"] == rc["id"]

    conf = await client.post(f"/api/inbound/receipts/{rc['id']}/confirm",
                             headers=H(tokens["planner"]), json={})
    assert conf.status_code == 200
    assert await pool_balance(client, tokens, a) == 6000


# ============================================================ returns


async def _pool_after_ab(client, tokens, tag_a="RET-A", tag_b="RET-B"):
    ids = await customer_codes(client, tokens)
    a, b = ids["CUST-A"], ids["CUST-B"]
    rc_a = await receive_bar(client, tokens, a, f"{tag_a}-6000")
    rc_b = await receive_bar(client, tokens, b, f"{tag_b}-6000")
    ta = await customer_token(client, "a")
    tb = await customer_token(client, "b")
    await make_auth(client, ta)
    await make_auth(client, tb)
    oa = await make_order(client, tokens, a, 2400, project="RET-PRJ")
    ob = await make_order(client, tokens, b, 3400, project="RET-PRJ")
    assert (await cut(client, tokens, oa, mat_id(rc_a), 2400, f"{tag_a}-K1")).status_code == 200
    assert (await cut(client, tokens, ob, mat_id(rc_a), 3400, f"{tag_a}-K2")).status_code == 200
    mats = (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
    mb = next(m for m in mats if m["tag"] == f"{tag_b}-6000")
    return a, b, mb["id"]


async def test_cut_segment_return_deducts_new_kerf_only_on_delivery(client, tokens):
    a, b, mb_id = await _pool_after_ab(client, tokens)
    assert await pool_balance(client, tokens, a) == 3595

    cr = await client.post("/api/inbound/returns", headers=H(tokens["planner"]),
                           json={"customer_id": a, "requested_mm": 3590})
    rid = cr.json()["id"]
    al = await client.post(f"/api/inbound/returns/{rid}/allocations", headers=H(tokens["planner"]),
                           json={"allocations": [{"material_id": mb_id, "kind": "segment", "length_mm": 3590}]})
    assert al.status_code == 200, al.text
    ap = await client.post(f"/api/inbound/returns/{rid}/approve", headers=H(tokens["planner"]))
    assert ap.status_code == 200, ap.text
    approved = ap.json()
    assert approved["equity_cost_mm"] == 3595

    # Approved but not cut/handed over: nothing is shown as returned yet.
    assert approved["status"] == "approved"
    assert approved["returned_net_mm"] == 0
    mb = next(m for m in (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
              if m["id"] == mb_id)
    assert mb["remaining_length_mm"] == 6000 and mb["reserved_mm"] == 3595

    dv = await client.post(f"/api/inbound/returns/{rid}/deliver", headers=H(tokens["planner"]), json={})
    assert dv.status_code == 200, dv.text
    assert dv.json()["balance_after_mm"] == 0

    assert await pool_balance(client, tokens, a) == 0
    assert await pool_balance(client, tokens, b) == 2595
    mb = next(m for m in (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
              if m["id"] == mb_id)
    assert mb["remaining_length_mm"] == 2405 and mb["reserved_mm"] == 0

    ad = (await client.get(f"/api/inbound/customers/{a}", headers=H(tokens["planner"]))).json()
    ret_entries = [(e["entry_type"], e["delta_mm"]) for e in ad["entries"]
                   if e["entry_type"].startswith("return")]
    assert ("return_deliver", -3590) in ret_entries
    assert ("return_kerf", -5) in ret_entries

    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec
    assert rec["total_physical_on_hand_mm"] == 2595  # 190 + 2405


async def test_whole_bar_return(client, tokens):
    cid, ctok = await make_customer_login(client, tokens, "C-WHOLE", "wholecus")
    rc = await receive_bar(client, tokens, cid, "WHOLE-6000")
    cr = await client.post("/api/inbound/returns", headers=H(tokens["planner"]),
                           json={"customer_id": cid, "requested_mm": 6000, "return_kind": "whole_bar"})
    rid = cr.json()["id"]
    al = await client.post(f"/api/inbound/returns/{rid}/allocations", headers=H(tokens["planner"]),
                           json={"allocations": [{"material_id": mat_id(rc), "kind": "whole"}]})
    assert al.status_code == 200, al.text
    ap = await client.post(f"/api/inbound/returns/{rid}/approve", headers=H(tokens["planner"]))
    assert ap.status_code == 200, ap.text
    assert ap.json()["returned_net_mm"] == 0

    dv = await client.post(f"/api/inbound/returns/{rid}/deliver", headers=H(tokens["planner"]), json={})
    assert dv.status_code == 200, dv.text
    assert await pool_balance(client, tokens, cid) == 0
    detail = (await client.get(f"/api/inbound/returns/{rid}", headers=H(tokens["planner"]))).json()
    assert detail["status"] == "delivered" and detail["returned_net_mm"] == 6000
    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec


async def test_return_without_physical_goes_negotiation_not_fake_return(client, tokens):
    cid, _ = await make_customer_login(client, tokens, "C-NEG", "negcus")
    rc = await receive_bar(client, tokens, cid, "NEG-3000", length=3000)
    mid = mat_id(rc)
    # Lose the physical bar; equity remains and becomes an open claim.
    fc = await client.post("/api/inbound/compensations", headers=H(tokens["planner"]),
                           json={"customer_id": cid, "incident_type": "lost",
                                 "material_id": mid, "affected_equity_mm": 3000})
    assert fc.status_code == 200, fc.text
    rec = await reconciliation(client, tokens)
    assert rec["balanced"] and rec["total_open_lost_claim_mm"] == 3000

    sug = await client.post("/api/inbound/returns/suggest", headers=H(tokens["planner"]),
                            json={"customer_id": cid, "want_mm": 3000})
    assert sug.status_code == 200
    assert sug.json()["feasible"] is False

    cr = await client.post("/api/inbound/returns", headers=H(tokens["planner"]),
                           json={"customer_id": cid, "requested_mm": 3000})
    rid = cr.json()["id"]
    await client.post(f"/api/inbound/returns/{rid}/allocations", headers=H(tokens["planner"]),
                      json={"allocations": [{"material_id": mid, "kind": "segment", "length_mm": 3000}]})
    ap = await client.post(f"/api/inbound/returns/{rid}/approve", headers=H(tokens["planner"]))
    assert ap.status_code == 409
    assert ap.json()["detail"]["code"] == "material_not_deliverable"

    ng = await client.post(f"/api/inbound/returns/{rid}/negotiate", headers=H(tokens["planner"]),
                           json={"reason": "实物已丢失，无法分出合格材料"})
    assert ng.status_code == 200
    assert ng.json()["status"] == "negotiation"

    # Quota is never shown as returned and equity is untouched.
    detail = (await client.get(f"/api/inbound/returns/{rid}", headers=H(tokens["planner"]))).json()
    assert detail["returned_net_mm"] == 0
    assert await pool_balance(client, tokens, cid) == 3000


# ============================================================ defects / projects / compensation


async def test_hidden_defect_blocks_cut_without_any_posting(client, tokens):
    cid, _ = await make_customer_login(client, tokens, "C-DEF", "defcus")
    rc = await receive_bar(client, tokens, cid, "DEF-6000")
    mid = mat_id(rc)
    dz = await client.post(f"/api/inbound/materials/{mid}/defects", headers=H(tokens["inspector"]),
                           json={"zones": [{"start_mm": 2000, "end_mm": 2200, "reason": "内部探伤夹渣"}],
                                 "note": "收货后探伤发现隐蔽缺陷"})
    assert dz.status_code == 200, dz.text

    oid = await make_order(client, tokens, cid, 3000)  # region 0..3000 crosses 2000-2200
    bad = await cut(client, tokens, oid, mid, 3000, "DEF-CUT")
    assert bad.status_code == 409, bad.text
    assert bad.json()["detail"]["code"] == "defect_zone_violation"

    assert await pool_balance(client, tokens, cid) == 6000
    m = next(x for x in (await client.get("/api/inbound/materials", headers=H(tokens["planner"]))).json()["materials"]
             if x["id"] == mid)
    assert m["remaining_length_mm"] == 6000 and m["cursor_mm"] == 0

    # A quality/compensation case can be filed against the affected equity.
    fc = await client.post("/api/inbound/compensations", headers=H(tokens["planner"]),
                           json={"customer_id": cid, "incident_type": "hidden_defect",
                                 "material_id": mid, "affected_equity_mm": 1000,
                                 "description": "隐蔽缺陷导致可利用长度下降"})
    assert fc.status_code == 200, fc.text


async def test_project_allowlist_checked_before_processing(client, tokens):
    cid, _ = await make_customer_login(client, tokens, "C-PRJ", "prjcus")
    rc = await receive_bar(client, tokens, cid, "PRJ-6000", allowed_projects=["PRJ-OK"])
    mid = mat_id(rc)
    bad_order = await make_order(client, tokens, cid, 100, project="PRJ-NO")
    bad = await cut(client, tokens, bad_order, mid, 100, "PRJ-BAD")
    assert bad.status_code == 409
    assert bad.json()["detail"]["code"] == "project_not_allowed"

    good_order = await make_order(client, tokens, cid, 100, project="PRJ-OK")
    ok = await cut(client, tokens, good_order, mid, 100, "PRJ-GOOD")
    assert ok.status_code == 200, ok.text


async def test_lost_material_compensation_replace_and_cash(client, tokens):
    # Replacement keeps the mm identity balanced.
    cid, _ = await make_customer_login(client, tokens, "C-CMP1", "cmp1cus")
    rc = await receive_bar(client, tokens, cid, "CMP1-6000")
    mid = mat_id(rc)
    fc = await client.post("/api/inbound/compensations", headers=H(tokens["planner"]),
                           json={"customer_id": cid, "incident_type": "lost", "material_id": mid})
    assert fc.status_code == 200
    assert fc.json()["affected_equity_mm"] == 6000
    rs = await client.post(f"/api/inbound/compensations/{fc.json()['id']}/resolve",
                           headers=H(tokens["planner"]), json={"resolution_type": "replace_material"})
    assert rs.status_code == 200, rs.text
    assert rs.json()["status"] == "compensated"
    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec

    # Cash settlement writes the affected equity off.
    cid2, _ = await make_customer_login(client, tokens, "C-CMP2", "cmp2cus")
    rc2 = await receive_bar(client, tokens, cid2, "CMP2-6000")
    fc2 = await client.post("/api/inbound/compensations", headers=H(tokens["planner"]),
                            json={"customer_id": cid2, "incident_type": "lost", "material_id": mat_id(rc2)})
    cash = await client.post(f"/api/inbound/compensations/{fc2.json()['id']}/resolve",
                             headers=H(tokens["planner"]),
                             json={"resolution_type": "cash_settle", "amount_cents": 180000})
    assert cash.status_code == 200, cash.text
    assert await pool_balance(client, tokens, cid2) == 0
    rec2 = await reconciliation(client, tokens)
    assert rec2["balanced"], rec2

    # Cannot file more affected equity than the customer holds.
    cid3, _ = await make_customer_login(client, tokens, "C-CMP3", "cmp3cus")
    rc3 = await receive_bar(client, tokens, cid3, "CMP3-6000")
    over = await client.post("/api/inbound/compensations", headers=H(tokens["planner"]),
                             json={"customer_id": cid3, "incident_type": "lost",
                                   "material_id": mat_id(rc3), "affected_equity_mm": 99999})
    assert over.status_code == 409
    assert over.json()["detail"]["code"] == "affected_exceeds_equity"


async def test_demo_ab_loader_endpoint(client, tokens):
    r = await client.post("/api/inbound/demo/ab", headers=H(tokens["planner"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["already_loaded"] is False
    assert body["balances"] == {"A": 3595, "B": 2595, "sum": 6190}
    assert body["physical"]["DEMO-A-6000_remaining"] == 190
    assert body["physical"]["DEMO-B-6000_remaining"] == 6000
    rec = await reconciliation(client, tokens)
    assert rec["balanced"], rec
    # Idempotent: second click does not post again.
    r2 = await client.post("/api/inbound/demo/ab", headers=H(tokens["planner"]))
    assert r2.status_code == 200 and r2.json()["already_loaded"] is True
    assert await pool_balance(client, tokens, (await customer_codes(client, tokens))["CUST-A"]) == 3595


async def test_customer_overview_traces_claimable_mm_each_entry(client, tokens):
    ids = await customer_codes(client, tokens)
    a = ids["CUST-A"]
    atok = await customer_token(client, "a")
    await receive_bar(client, tokens, a, "TRACE-6000")
    ov = (await client.get("/api/my/overview", headers=H(atok))).json()
    assert ov["customer"]["code"] == "CUST-A"
    assert any(p["balance_mm"] == 6000 and p["available_mm"] == 6000 for p in ov["pools"])
    assert any(e["entry_type"] == "receipt" and e["delta_mm"] == 6000 for e in ov["entries"])
    assert ov["receipts"] and ov["receipts"][0]["items"][0]["tag"] == "TRACE-6000"
