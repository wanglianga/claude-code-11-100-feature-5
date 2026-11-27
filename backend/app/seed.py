"""Fictional inventory + demo accounts. Safe to run repeatedly."""
from __future__ import annotations

from sqlalchemy import select

from .db import SessionLocal
from .models import Bar, BarStatus, User
from .security import hash_password

DEMO_USERS = [
    ("planner", "项目负责人·李工", "planner", "planner123"),
    ("picker", "领料员·王师傅", "picker", "picker123"),
    ("picker2", "领料员·赵师傅", "picker", "picker123"),
    ("cutter", "锯切员·陈师傅", "cutter", "cutter123"),
    ("inspector", "余料验收员·周工", "inspector", "inspector123"),
]

# tag, material, grade, nominal, measured, defect zones, location, note
DEMO_BARS = [
    # The worked example from the brief: 6000 x2 + 4000 x1, all grade A
    ("Y-A-6000-01", "Q235方钢", "A", 6000, 6000, [], "A-01-01", "同等级库存，例题原材"),
    ("Y-A-6000-02", "Q235方钢", "A", 6000, 6000, [], "A-01-02", "同等级库存，例题原材"),
    ("Y-A-4000-01", "Q235方钢", "A", 4000, 4000, [], "A-01-03", "同等级库存，例题原材"),
    # Extra stock for other scenarios
    ("Y-A-6000-03", "Q235方钢", "A", 6000, 5988, [], "A-01-04", "实测比标称短 12mm"),
    (
        "Y-A-6000-04",
        "Q235方钢",
        "A",
        6000,
        6000,
        [{"start_mm": 2490, "end_mm": 2690, "reason": "结疤锈蚀"}],
        "A-02-01",
        "禁切区 2490-2690mm，成品不得跨越",
    ),
    (
        "Y-A-8000-01",
        "Q235方钢",
        "A",
        8000,
        8000,
        [{"start_mm": 3980, "end_mm": 4080, "reason": "夹渣"}],
        "A-02-02",
        "禁切区 3980-4080mm",
    ),
    ("Y-B-6000-01", "Q235方钢", "B", 6000, 6000, [], "B-01-01", "降低等级，可替代 A 用于非受力件"),
    ("Y-B-5000-01", "Q235方钢", "B", 5000, 4990, [], "B-01-02", "实测 4990mm"),
    ("Y-C-6000-01", "Q235方钢", "C", 6000, 6000, [], "C-01-01", "最低等级"),
    ("Y-A-3000-01", "Q235方钢", "A", 3000, 3000, [], "A-01-05", "短料"),
    # Different material must not be mixed into a Q235 plan
    ("Y-A-6061-01", "6061铝管", "A", 6000, 6000, [], "L-01-01", "其他材质，排料不得混用"),
]


async def seed_if_empty() -> None:
    async with SessionLocal() as db:
        users = (await db.scalars(select(User))).all()
        if not users:
            for username, display, role, pwd in DEMO_USERS:
                db.add(
                    User(
                        username=username,
                        display_name=display,
                        role=role,
                        password_hash=hash_password(pwd),
                    )
                )
        existing_tags = set((await db.scalars(select(Bar.tag))).all())
        for tag, material, grade, nominal, measured, zones, loc, note in DEMO_BARS:
            if tag in existing_tags:
                continue
            db.add(
                Bar(
                    tag=tag,
                    material=material,
                    grade=grade,
                    nominal_length_mm=nominal,
                    measured_length_mm=measured,
                    defect_zones=zones,
                    location=loc,
                    status=BarStatus.AVAILABLE,
                    note=note,
                )
            )
        await db.commit()

        # Customer-supplied-material portal accounts (CUST-A / CUST-B).
        from .services.inbound import ensure_demo_customers

        await ensure_demo_customers(db)


if __name__ == "__main__":
    asyncio_run = __import__("asyncio").run
    asyncio_run(seed_if_empty())
    print("seed done")
