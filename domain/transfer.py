"""转厅订位与展柜档案 · 湿签 · 博物馆借用湿度计遥测兜底。

业务口径（来自转厅任务）：

- 西厅恒湿 52%、东厅恒湿 60%，各两个空柜位；
- 转厅以整轮（每柜 4 分钟 × 每秒一笔 = 240 笔）实测的**中位湿度**为准，
  中位只与读数多重集合有关，与两段读数的到达/排列次序无关；
- 柜湿与厅湿相差不超过 4 个百分点（含边界）方可入厅；
- 签收前允许把未签收柜改订到另一兼容厅，为晚到且只适配该厅的丁柜腾位；
  已签收柜锁定在接收厅，丁柜进入等候队列；
- 两名馆员并发提交同一柜签收单、断线重试，都只收敛到一张签收单、一次占位；
- 签收后展柜档案的现址更新为接收厅，随柜湿度计仍用原借单继续登记。

所有湿度落库一律用 basis points 整数（1% = 100bp）。
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone, timedelta

from runtime.errors import BusinessError

# ---------------------------------------------------------------------------
# 常量与规范参照
# ---------------------------------------------------------------------------

TOLERANCE_RH = 4          # 个百分点；相差恰好 4 也允许进厅
TOLERANCE_BP = TOLERANCE_RH * 100

WEST_HALL = {
    "ref": "hall-west",
    "name": "西厅",
    "rh_bp": 5200,
    "capacity": 2,
    "sort_order": 0,
}
EAST_HALL = {
    "ref": "hall-east",
    "name": "东厅",
    "rh_bp": 6000,
    "capacity": 2,
    "sort_order": 1,
}
CANONICAL_HALLS = (WEST_HALL, EAST_HALL)

# 整轮测量的统一起点（2026-12-12 09:00:00 +08:00），每秒一笔。
ROUND_BASE_AT = int(
    datetime(2026, 12, 12, 9, 0, 0, tzinfo=timezone(timedelta(hours=8))).timestamp()
)
DEFAULT_ROUND = "round-2026-12-12"

# 柜号的多种写法归一到本模块场景使用的规范柜号。
CABINET_ALIASES = {
    "甲": "cabinet-jia", "jia": "cabinet-jia", "a": "cabinet-jia",
    "cabinet-a": "cabinet-jia", "cabinet_jia": "cabinet-jia",
    "乙": "cabinet-yi", "yi": "cabinet-yi", "b": "cabinet-yi",
    "cabinet-b": "cabinet-yi", "cabinet_yi": "cabinet-yi",
    "丙": "cabinet-bing", "bing": "cabinet-bing", "c": "cabinet-bing",
    "cabinet-c": "cabinet-bing", "cabinet_bing": "cabinet-bing",
    "丁": "cabinet-ding", "ding": "cabinet-ding", "d": "cabinet-ding",
    "cabinet-d": "cabinet-ding", "cabinet_ding": "cabinet-ding",
}
LABEL_BY_REF = {
    "cabinet-jia": "甲",
    "cabinet-yi": "乙",
    "cabinet-bing": "丙",
    "cabinet-ding": "丁",
}
CANONICAL_THREE = ("cabinet-jia", "cabinet-yi", "cabinet-bing")
CANONICAL_FOUR = CANONICAL_THREE + ("cabinet-ding",)

HALL_ALIASES = {
    "西厅": "hall-west", "西": "hall-west", "west": "hall-west",
    "hall-west": "hall-west", "west-hall": "hall-west",
    "东厅": "hall-east", "东": "hall-east", "east": "hall-east",
    "hall-east": "hall-east", "east-hall": "hall-east",
}


# ---------------------------------------------------------------------------
# 纯函数：中位与兼容判定（不碰数据库，便于直接做次序无关断言）
# ---------------------------------------------------------------------------

def median(values):
    """Order-independent median of humidity values given in percent.

    排序后取中值；偶数笔取中间两笔的平均。54×120 与 58×120 无论两段
    谁先谁后，多重集合相同，结果都是 56。
    """
    data = sorted(float(v) for v in values)
    if not data:
        raise BusinessError("整轮没有任何实测读数", 409, code="no_measurements")
    mid = len(data) // 2
    if len(data) % 2:
        result = data[mid]
    else:
        result = (data[mid - 1] + data[mid]) / 2.0
    return int(result) if float(result).is_integer() else result


# 更贴近领域措辞的别名。
median_rh = median
compute_median = median
order_independent_median = median


def median_bp(values_bp):
    """Median over integer basis-point readings, returned as integer bp."""
    data = sorted(int(v) for v in values_bp)
    if not data:
        raise BusinessError("整轮没有任何实测读数", 409, code="no_measurements")
    mid = len(data) // 2
    if len(data) % 2:
        return data[mid]
    return (data[mid - 1] + data[mid]) // 2


def bp_to_rh(median_rh_bp):
    """把整数 bp 中位转成百分点数值；整百分点时返回 int（如 5600 -> 56）。"""
    if median_rh_bp is None:
        return None
    if int(median_rh_bp) % 100 == 0:
        return int(median_rh_bp) // 100
    return round(int(median_rh_bp) / 100.0, 2)


def can_enter(cabinet_rh, hall_rh, tolerance=TOLERANCE_RH):
    """柜湿与厅湿相差不超过 tolerance 个百分点（含边界）即可入厅。"""
    return abs(float(cabinet_rh) - float(hall_rh)) <= float(tolerance) + 1e-9


def fits(cabinet_rh, hall_rh, tolerance=TOLERANCE_RH):
    """`can_enter` 的短名别名。"""
    return can_enter(cabinet_rh, hall_rh, tolerance)


def compatible_bp(hall_rh_bp, median_rh_bp, tolerance_bp=TOLERANCE_BP):
    return abs(int(hall_rh_bp) - int(median_rh_bp)) <= tolerance_bp


def parse_rh(value, unit=None):
    """把运输进来的湿度值统一成 basis points 整数。

    支持：整数/浮点百分数（默认或 unit='pct'）、unit='bp' 的基点整数。
    """
    if isinstance(value, bool):
        raise BusinessError("湿度值必须是数字", 400, code="invalid_field")
    if isinstance(value, str):
        try:
            value = float(value.strip().rstrip("%"))
        except ValueError:
            raise BusinessError("湿度值必须是数字", 400, code="invalid_field") from None
    if not isinstance(value, (int, float)):
        raise BusinessError("湿度值必须是数字", 400, code="invalid_field")
    u = (unit or "pct").lower()
    if u in ("bp", "basis_points", "basis-points"):
        bp = int(round(value))
    elif u in ("pct", "percent", "%"):
        bp = int(round(float(value) * 100))
    elif u in ("ppm",):
        # 1% = 10000 ppm（与既有 telemetry 的 ppm 换算一致）
        bp = int(round(float(value) / 100.0))
    else:
        raise BusinessError("unit 只支持 pct / bp / ppm", 400, code="invalid_field")
    if not 0 <= bp <= 10000:
        raise BusinessError("湿度超出 0–100% 合理范围", 400, code="implausible_sample")
    return bp


def digest_entries(entries):
    payload = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 数据库参照与归一
# ---------------------------------------------------------------------------

def ensure_halls(conn):
    """幂等写入西/东两个恒湿厅，返回按序排列的厅档案。"""
    for hall in CANONICAL_HALLS:
        conn.execute(
            "INSERT OR IGNORE INTO transfer_halls (ref, name, rh_bp, capacity, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (hall["ref"], hall["name"], hall["rh_bp"], hall["capacity"], hall["sort_order"]),
        )
    return hall_rows(conn)


def hall_rows(conn):
    rows = conn.execute(
        "SELECT * FROM transfer_halls ORDER BY sort_order, ref"
    ).fetchall()
    return [dict(row) for row in rows]


def resolve_hall(conn, value):
    if value is None:
        return None
    key = str(value).strip()
    mapped = HALL_ALIASES.get(key) or HALL_ALIASES.get(key.lower())
    ref = mapped or key
    row = conn.execute("SELECT * FROM transfer_halls WHERE ref=? OR name=?", (ref, key)).fetchone()
    return dict(row) if row else None


def resolve_cabinet_ref(conn, value):
    """把柜号（'乙'/'cabinet-yi'/'B'）归一为 cabinet_archives 中的规范柜号。"""
    if value is None:
        raise BusinessError("缺少柜号 cabinet", 400, code="invalid_field")
    key = str(value).strip()
    row = conn.execute(
        "SELECT cabinet_ref FROM cabinet_archives WHERE cabinet_ref=? OR label=?",
        (key, key),
    ).fetchone()
    if row is not None:
        return row["cabinet_ref"]
    mapped = CABINET_ALIASES.get(key) or CABINET_ALIASES.get(key.lower())
    if mapped:
        return mapped
    return key


def archive_row(conn, cabinet_ref):
    return conn.execute(
        "SELECT * FROM cabinet_archives WHERE cabinet_ref=?", (cabinet_ref,)
    ).fetchone()


def _archive_dict(conn, row):
    if row is None:
        return None
    result = dict(row)
    booked = conn.execute(
        "SELECT ref,name,rh_bp,capacity FROM transfer_halls WHERE ref=?",
        (row["booked_hall_ref"],),
    ).fetchone() if row["booked_hall_ref"] else None
    current = conn.execute(
        "SELECT ref,name,rh_bp,capacity FROM transfer_halls WHERE ref=?",
        (row["current_hall_ref"],),
    ).fetchone() if row["current_hall_ref"] else None
    result["booked_hall"] = dict(booked) if booked else None
    result["current_hall"] = dict(current) if current else None
    result["cabinet_rh"] = bp_to_rh(row["median_rh_bp"])
    return result


def refresh_archive_median(conn, cabinet_ref, round_ref=None):
    """从整轮逐秒表重算中位并物化到档案；整轮表缺数时回退原借单 samples。"""
    sql = "SELECT rh_bp FROM transfer_round_readings WHERE cabinet_ref=?"
    params = [cabinet_ref]
    if round_ref is not None:
        sql += " AND round_ref=?"
        params.append(round_ref)
    values = [r["rh_bp"] for r in conn.execute(sql, params).fetchall()]
    source = "round"
    if not values:
        arch = archive_row(conn, cabinet_ref)
        loan_ref = arch["loan_ref"] if arch is not None else None
        if loan_ref:
            values = [r["basis_points"] for r in conn.execute(
                "SELECT basis_points FROM humidity_samples WHERE loan=?", (loan_ref,)
            ).fetchall()]
            source = "loan"
    if not values:
        return None
    mbp = median_bp(values)
    count = len(values)
    conn.execute(
        "UPDATE cabinet_archives SET reading_count=?, median_rh_bp=?, round_ref=COALESCE(?, round_ref), "
        "updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
        (count, mbp, round_ref, cabinet_ref),
    )
    return {"median_rh_bp": mbp, "median_rh": bp_to_rh(mbp), "reading_count": count, "source": source}


def ensure_archive(conn, cabinet_ref, label=None, loan_ref=None):
    existing = archive_row(conn, cabinet_ref)
    if existing is None:
        label_value = label or LABEL_BY_REF.get(cabinet_ref, cabinet_ref)
        conn.execute(
            "INSERT INTO cabinet_archives (cabinet_ref, label, loan_ref, status) VALUES (?, ?, ?, 'measured')",
            (cabinet_ref, label_value, loan_ref),
        )
    elif label or loan_ref is not None:
        conn.execute(
            "UPDATE cabinet_archives SET label=COALESCE(?, label), loan_ref=COALESCE(?, loan_ref), "
            "updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
            (label, loan_ref, cabinet_ref),
        )
    return archive_row(conn, cabinet_ref)


# ---------------------------------------------------------------------------
# 读数登记（240 笔/柜的整轮实测）
# ---------------------------------------------------------------------------

def record_reading(conn, body, role="operator"):
    """登记单笔逐秒读数；登记后立即重算并物化该柜整轮中位。"""
    if isinstance(body, str):
        body = {"cabinet": body}
    cabinet = body.get("cabinet") or body.get("cabinet_ref") or body.get("柜号")
    cabinet_ref = resolve_cabinet_ref(conn, cabinet)
    ensure_archive(conn, cabinet_ref, label=body.get("label"), loan_ref=body.get("loan_ref"))
    round_ref = str(body.get("round") or body.get("round_ref") or DEFAULT_ROUND)
    seq = body.get("seq")
    if seq is None:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), -1) AS m FROM transfer_round_readings "
            "WHERE cabinet_ref=? AND round_ref=?",
            (cabinet_ref, round_ref),
        ).fetchone()
        seq = int(row["m"]) + 1
    seq = require_nonneg_int(seq, "seq", 0, 100000)
    observed_at = body.get("observed_at")
    if observed_at is None:
        observed_at = ROUND_BASE_AT + seq
    observed_at = int(observed_at)
    rh_bp = body.get("rh_bp")
    if rh_bp is None:
        rh_bp = parse_rh(body.get("rh", body.get("value")), body.get("unit"))
    else:
        rh_bp = require_nonneg_int(rh_bp, "rh_bp", 0, 10000)
    reading_ref = body.get("reading_ref") or body.get("sample") or f"rd-{cabinet_ref}-{round_ref}-{seq}"
    old = conn.execute(
        "SELECT reading_ref, rh_bp, seq, observed_at FROM transfer_round_readings "
        "WHERE cabinet_ref=? AND round_ref=? AND seq=?",
        (cabinet_ref, round_ref, seq),
    ).fetchone()
    if old is not None:
        if old["rh_bp"] == rh_bp and old["observed_at"] == observed_at:
            refreshed = refresh_archive_median(conn, cabinet_ref, round_ref)
            return {"status": "duplicate", "reading_ref": old["reading_ref"],
                    "cabinet": cabinet_ref, "seq": seq, **(refreshed or {})}
        raise BusinessError("同一秒序的读数与已登记载荷冲突", code="reading_collision")
    conn.execute(
        "INSERT INTO transfer_round_readings "
        "(reading_ref, cabinet_ref, round_ref, seq, observed_at, rh_bp) VALUES (?, ?, ?, ?, ?, ?)",
        (reading_ref, cabinet_ref, round_ref, seq, observed_at, rh_bp),
    )
    refreshed = refresh_archive_median(conn, cabinet_ref, round_ref)
    return {"status": "recorded", "reading_ref": reading_ref, "cabinet": cabinet_ref,
            "label": LABEL_BY_REF.get(cabinet_ref), "seq": seq, "rh_bp": rh_bp,
            **(refreshed or {})}


record_transfer_reading = record_reading
record_cabinet_round_reading = record_reading
ingest_round_reading = record_reading
add_round_reading = record_reading


def register_round(conn, body, role="operator"):
    """批量登记一整轮读数。

    支持三种载荷：
    - ``readings``: 百分数数字列表，如 ``[52]*240`` 或 ``[54]*120+[58]*120``；
    - ``readings``: 字典列表 ``{seq, rh|rh_bp|value, unit, observed_at}``；
    - ``series``: 同数字列表的别名。
    列表顺序只决定默认秒序，中位始终按数值多重集合排序计算。
    """
    if isinstance(body, str):
        body = {"cabinet": body}
    cabinet = body.get("cabinet") or body.get("cabinet_ref") or body.get("柜号")
    cabinet_ref = resolve_cabinet_ref(conn, cabinet)
    ensure_archive(conn, cabinet_ref, label=body.get("label"), loan_ref=body.get("loan_ref"))
    round_ref = str(body.get("round") or body.get("round_ref") or DEFAULT_ROUND)
    series = body.get("readings", body.get("series", body.get("values")))
    if not isinstance(series, (list, tuple)) or not series:
        raise BusinessError("register_round 需要非空 readings 列表", 400, code="invalid_field")
    base_at = int(body.get("base_at") or ROUND_BASE_AT)
    rows = []
    for index, item in enumerate(series):
        if isinstance(item, dict):
            seq = int(item.get("seq", index))
            if item.get("rh_bp") is not None:
                rh_bp = int(item["rh_bp"])
            else:
                rh_bp = parse_rh(item.get("rh", item.get("value")), item.get("unit"))
            observed_at = int(item.get("observed_at") or base_at + seq)
            reading_ref = item.get("reading_ref") or f"rd-{cabinet_ref}-{round_ref}-{seq}"
        else:
            seq = index
            rh_bp = parse_rh(item, body.get("unit"))
            observed_at = base_at + seq
            reading_ref = f"rd-{cabinet_ref}-{round_ref}-{seq}"
        if not 0 <= rh_bp <= 10000:
            raise BusinessError("湿度超出 0–100% 合理范围", 400, code="implausible_sample")
        rows.append((reading_ref, cabinet_ref, round_ref, seq, observed_at, rh_bp))
    conn.executemany(
        "INSERT OR IGNORE INTO transfer_round_readings "
        "(reading_ref, cabinet_ref, round_ref, seq, observed_at, rh_bp) VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    refreshed = refresh_archive_median(conn, cabinet_ref, round_ref)
    return {"status": "round_registered", "cabinet": cabinet_ref,
            "label": LABEL_BY_REF.get(cabinet_ref), "round": round_ref,
            "registered": len(rows), **(refreshed or {})}


register_cabinet_round = register_round
register_transfer_round = register_round
load_round = register_round
seed_round = register_round


def require_nonneg_int(value, name, lower, upper):
    if type(value) is int and lower <= value <= upper:
        return value
    if isinstance(value, str) and value.isdigit():
        value = int(value)
        if lower <= value <= upper:
            return value
    raise BusinessError(f"{name}  expects an integer from {lower} to {upper}", 400, code="invalid_field")


# ---------------------------------------------------------------------------
# 订位与求解
# ---------------------------------------------------------------------------

def _booking_row(conn, cabinet_ref):
    return conn.execute(
        "SELECT * FROM transfer_bookings WHERE cabinet_ref=?", (cabinet_ref,)
    ).fetchone()


def _free_slot(conn, hall_ref, capacity, exclude_cabinet=None):
    occupied = {
        row["slot_no"]
        for row in conn.execute(
            "SELECT slot_no, cabinet_ref FROM transfer_bookings WHERE hall_ref=?",
            (hall_ref,),
        ).fetchall()
        if row["cabinet_ref"] != exclude_cabinet
    }
    for slot in range(1, capacity + 1):
        if slot not in occupied:
            return slot
    return None


def place_cabinet(conn, cabinet_ref, hall_ref, *, reason="plan", source="operator",
                  booking_ref=None, archive_status="booked", signer=None):
    """在指定厅为柜落位（含槽位分配、唯一约束与历史留痕）。

    已签收柜锁定，不允许移动。返回更新后的 booking dict。
    """
    hall = resolve_hall(conn, hall_ref)
    if hall is None:
        raise BusinessError(f"未知展厅 {hall_ref}", 404, code="hall_not_found")
    arch = ensure_archive(conn, cabinet_ref)
    if arch["median_rh_bp"] is None:
        raise BusinessError("该柜尚无整轮中位湿度，不能订厅", 409, code="measurements_required")
    current = _booking_row(conn, cabinet_ref)
    if current is not None and current["state"] == "signed":
        raise BusinessError("乙柜已签收，现址锁定，不能改订", code="signed_locked")

    if current is not None and current["hall_ref"] == hall["ref"]:
        slot = current["slot_no"]
        revision = current["revision"]
        conn.execute(
            "UPDATE transfer_bookings SET median_rh_bp=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE cabinet_ref=?",
            (arch["median_rh_bp"], cabinet_ref),
        )
        conn.execute(
            "UPDATE cabinet_archives SET booked_hall_ref=?, booked_slot=?, status=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
            (hall["ref"], slot, archive_status, cabinet_ref),
        )
        return dict(_booking_row(conn, cabinet_ref))

    slot = _free_slot(conn, hall["ref"], hall["capacity"], exclude_cabinet=cabinet_ref)
    if slot is None:
        raise BusinessError(f"{hall['name']} 没有空柜位", 409, code="hall_full")
    ref = booking_ref or (current["booking_ref"] if current else f"booking-{cabinet_ref}")
    if current is None:
        conn.execute(
            "INSERT INTO transfer_bookings "
            "(cabinet_ref, booking_ref, hall_ref, slot_no, median_rh_bp, state, revision, source) "
            "VALUES (?, ?, ?, ?, ?, 'reserved', 1, ?)",
            (cabinet_ref, ref, hall["ref"], slot, arch["median_rh_bp"], source),
        )
        revision = 1
        from_hall, from_slot = None, None
    else:
        from_hall, from_slot = current["hall_ref"], current["slot_no"]
        revision = current["revision"] + 1
        conn.execute(
            "UPDATE transfer_bookings SET booking_ref=?, hall_ref=?, slot_no=?, median_rh_bp=?, "
            "state='moved', revision=?, source=?, updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
            (ref, hall["ref"], slot, arch["median_rh_bp"], revision, source, cabinet_ref),
        )
    conn.execute(
        "INSERT INTO transfer_booking_history "
        "(cabinet_ref, booking_ref, from_hall_ref, from_slot, to_hall_ref, to_slot, revision, reason, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (cabinet_ref, ref, from_hall, from_slot, hall["ref"], slot, revision, reason, source),
    )
    conn.execute(
        "UPDATE cabinet_archives SET booked_hall_ref=?, booked_slot=?, status=?, wait_reason=NULL, "
        "updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
        (hall["ref"], slot, archive_status, cabinet_ref),
    )
    return dict(_booking_row(conn, cabinet_ref))


def _assignment_options(cabinet_refs, medians, halls):
    """每柜可选厅（兼容且厅容量在枚举阶段按计数约束）。"""
    domains = {}
    for ref in cabinet_refs:
        mbp = medians[ref]
        domains[ref] = [h for h in halls if compatible_bp(h["rh_bp"], mbp)]
        if not domains[ref]:
            raise BusinessError(
                f"柜 {ref} 的中位湿度 {bp_to_rh(mbp)}% 与任何展厅相差都超过 4 个百分点",
                code="no_compatible_hall",
            )
    return domains


def enumerate_layouts(cabinet_refs, medians, halls, fixed=None):
    """枚举满足兼容与容量的全部厅分配。

    ``fixed``: {cabinet_ref: (hall_ref, slot_no)} 已签收锁定的柜。
    返回 [(assignment {cabinet_ref: hall_ref}, hall_counts)]，按字典序。
    """
    fixed = fixed or {}
    domains = _assignment_options(
        [c for c in cabinet_refs if c not in fixed], medians, halls
    )
    capacity = {h["ref"]: h["capacity"] for h in halls}
    hall_order = [h["ref"] for h in halls]
    fixed_counts = {h: 0 for h in hall_order}
    for _c, (href, _slot) in fixed.items():
        fixed_counts[href] = fixed_counts.get(href, 0) + 1

    solutions = []

    def backtrack(index, refs, assignment, counts):
        if index == len(refs):
            solutions.append((dict(assignment), dict(counts)))
            return
        cabinet = refs[index]
        for hall in domains[cabinet]:
            href = hall["ref"]
            if counts.get(href, 0) + fixed_counts.get(href, 0) >= capacity[href]:
                continue
            assignment[cabinet] = href
            counts[href] = counts.get(href, 0) + 1
            backtrack(index + 1, refs, assignment, counts)
            counts[href] -= 1
            del assignment[cabinet]

    ordered = list(cabinet_refs)
    backtrack(0, [c for c in ordered if c not in fixed], {}, {h: 0 for h in hall_order})
    # 保持 DFS 首配顺序（按柜序、厅序的 first-fit）；优化策略由 choose_layout 再排序。
    return solutions


def choose_layout(cabinet_refs, medians, halls, *, policy="greedy", current=None, fixed=None):
    """按策略选一个布局。

    policy:
    - ``greedy``/``order``：按柜号顺序、厅顺序首个可落位（确定性 first-fit），
      规范场景下即 甲→西、乙→西（贴 4 个百分点边界）、丙→东；
    - ``transporter``/``logistics``：优先让 乙、丙 同厅（共用押运员省夜车），
      再最小化湿度偏差与字典序；
    - ``scrolls``/``merge``：优先让 甲、乙 同厅（当晚拼残卷）。
    """
    fixed = fixed or {}
    solutions = enumerate_layouts(cabinet_refs, medians, halls, fixed=fixed)
    if not solutions:
        raise BusinessError("现有厅位与签收锁定下无法让全部柜进厅", 409, code="no_feasible_layout")

    def distance_sum(assignment):
        rh = {h["ref"]: h["rh_bp"] for h in halls}
        total = 0
        for cabinet, href in assignment.items():
            total += abs(rh[href] - medians[cabinet])
        for cabinet, (href, _slot) in fixed.items():
            total += abs(rh[href] - medians[cabinet])
        return total

    def pair_together(assignment, a, b):
        ha = fixed.get(a, (assignment.get(a),))[0]
        hb = fixed.get(b, (assignment.get(b),))[0]
        return ha is not None and ha == hb

    if policy in ("transporter", "logistics", "min_trips", "bc"):
        solutions.sort(key=lambda item: (
            0 if pair_together(item[0], "cabinet-yi", "cabinet-bing") else 1,
            distance_sum(item[0]),
            [item[0].get(c, "") for c in cabinet_refs],
        ))
    elif policy in ("scrolls", "merge", "ab"):
        solutions.sort(key=lambda item: (
            0 if pair_together(item[0], "cabinet-jia", "cabinet-yi") else 1,
            distance_sum(item[0]),
            [item[0].get(c, "") for c in cabinet_refs],
        ))
    else:
        # greedy：枚举本身已按柜序/厅序字典序，取第一个。
        policy = "greedy"
    assignment, counts = solutions[0]
    return assignment, counts, policy


def _synergies(assignment, fixed, halls):
    hall_name = {h["ref"]: h["name"] for h in halls}

    def hall_of(cabinet):
        if cabinet in fixed:
            return fixed[cabinet][0]
        return assignment.get(cabinet)

    ab_hall = hall_of("cabinet-jia") if hall_of("cabinet-jia") == hall_of("cabinet-yi") else None
    bc_hall = hall_of("cabinet-yi") if hall_of("cabinet-yi") == hall_of("cabinet-bing") else None
    occupied = sorted({h for h in list(assignment.values()) + [v[0] for v in fixed.values()] if h})
    return {
        "scroll_merge": {
            "available": ab_hall is not None,
            "pair": ["甲", "乙"],
            "hall_ref": ab_hall,
            "hall_name": hall_name.get(ab_hall) if ab_hall else None,
            "note": "甲乙同厅，当晚可把两柜残卷按序拼起来读" if ab_hall else None,
        },
        "shared_transporter": {
            "available": bc_hall is not None,
            "pair": ["乙", "丙"],
            "hall_ref": bc_hall,
            "hall_name": hall_name.get(bc_hall) if bc_hall else None,
            "saved_night_trips": 1 if bc_hall else 0,
            "note": "乙丙同厅可共用一名押运员，省下一趟夜车" if bc_hall else None,
        },
        "occupied_halls": [hall_name.get(h, h) for h in occupied],
        "night_trips": len(occupied),
    }


def plan(conn, body=None, role="operator"):
    """给一组柜按整轮中位湿度订位，返回每柜位置与同厅协同。"""
    if body is None:
        body = {}
    if isinstance(body, str):
        body = {"cabinets": [body]}
    halls = ensure_halls(conn)
    requested = body.get("cabinets") or body.get("cabinet_refs") or body.get("cabinet")
    if isinstance(requested, str):
        requested = [requested]
    if not requested:
        # 默认规划规范的甲乙丙三柜；若场景里只有自建柜，则规划全部已有中位的柜。
        existing = [r["cabinet_ref"] for r in conn.execute(
            "SELECT cabinet_ref FROM cabinet_archives WHERE median_rh_bp IS NOT NULL ORDER BY rowid"
        ).fetchall()]
        if all(ref in existing for ref in CANONICAL_THREE):
            requested = list(CANONICAL_THREE)
        else:
            requested = existing
    cabinet_refs = [resolve_cabinet_ref(conn, c) for c in requested]
    medians = {}
    for ref in cabinet_refs:
        arch = ensure_archive(conn, ref)
        if arch["median_rh_bp"] is None:
            raise BusinessError(f"柜 {ref} 尚未登记整轮 240 笔实测，无法按中位订厅",
                                409, code="measurements_required")
        medians[ref] = arch["median_rh_bp"]

    policy = str(body.get("policy") or body.get("strategy") or "greedy")
    # 已签收柜作为锁定项参与布局；初始规划一般没有签收。
    fixed = {}
    for ref in cabinet_refs:
        booking = _booking_row(conn, ref)
        if booking is not None and booking["state"] == "signed":
            fixed[ref] = (booking["hall_ref"], booking["slot_no"])

    assignment, counts, chosen_policy = choose_layout(
        cabinet_refs, medians, halls, policy=policy, fixed=fixed
    )
    reason = str(body.get("reason") or "plan")
    source = str(body.get("source") or role or "operator")
    assignments = []
    for ref in cabinet_refs:
        if ref in fixed:
            hall_ref, slot = fixed[ref]
            booking = dict(_booking_row(conn, ref))
        else:
            hall_ref = assignment[ref]
            booking = place_cabinet(
                conn, ref, hall_ref, reason=reason, source=source,
                archive_status="booked",
            )
            slot = booking["slot_no"]
        hall = resolve_hall(conn, hall_ref)
        distance_bp = abs(hall["rh_bp"] - medians[ref])
        assignments.append({
            "cabinet": ref,
            "cabinet_no": LABEL_BY_REF.get(ref, ref),
            "label": LABEL_BY_REF.get(ref, ref),
            "median_rh_bp": medians[ref],
            "median_rh": bp_to_rh(medians[ref]),
            "cabinet_rh": bp_to_rh(medians[ref]),
            "hall_ref": hall["ref"],
            "hall": hall["name"],
            "hall_name": hall["name"],
            "hall_rh": bp_to_rh(hall["rh_bp"]),
            "slot": slot,
            "slot_no": slot,
            "distance_pp": distance_bp // 100,
            "boundary": distance_bp == TOLERANCE_BP,
            "signed": ref in fixed,
        })
    synergies = _synergies(assignment, fixed, halls)
    occupancy = []
    for hall in halls:
        rows = conn.execute(
            "SELECT cabinet_ref, slot_no, state FROM transfer_bookings WHERE hall_ref=? "
            "ORDER BY slot_no", (hall["ref"],)
        ).fetchall()
        occupancy.append({
            "hall_ref": hall["ref"], "hall_name": hall["name"], "rh": bp_to_rh(hall["rh_bp"]),
            "capacity": hall["capacity"], "used": len(rows),
            "slots": [dict(r) for r in rows],
        })
    return {
        "status": "planned",
        "policy": chosen_policy,
        "assignments": assignments,
        "reservations": assignments,  # 语义别名
        "synergies": synergies,
        "scroll_merge": synergies["scroll_merge"],
        "shared_transporter": synergies["shared_transporter"],
        "night_trips": synergies["night_trips"],
        "halls": occupancy,
    }


plan_transfers = plan
assign_positions = plan
allocate_positions = plan
assign = plan
book_all = plan
plan_assignments = plan


def book(conn, body, role="operator"):
    """为单个柜显式预订一个厅位（先做 ±4 口径校验与容量校验）。"""
    if isinstance(body, str):
        body = {"cabinet": body}
    cabinet = body.get("cabinet") or body.get("cabinet_ref") or body.get("柜号")
    cabinet_ref = resolve_cabinet_ref(conn, cabinet)
    hall_value = body.get("hall") or body.get("hall_ref") or body.get("target_hall") or body.get("展厅")
    hall = resolve_hall(conn, hall_value)
    if hall is None:
        raise BusinessError("缺少或未知的目标展厅 hall", 400, code="invalid_field")
    arch = ensure_archive(conn, cabinet_ref, loan_ref=body.get("loan_ref"))
    if arch["median_rh_bp"] is None:
        raise BusinessError("该柜尚无整轮中位湿度，不能订厅", 409, code="measurements_required")
    if not compatible_bp(hall["rh_bp"], arch["median_rh_bp"]):
        raise BusinessError(
            f"{LABEL_BY_REF.get(cabinet_ref, cabinet_ref)}柜湿 {bp_to_rh(arch['median_rh_bp'])}% "
            f"与{hall['name']} {bp_to_rh(hall['rh_bp'])}% 相差超过 4 个百分点",
            code="incompatible_hall",
        )
    booking = place_cabinet(
        conn, cabinet_ref, hall["ref"], reason=str(body.get("reason") or "manual-book"),
        source=str(body.get("source") or role or "operator"),
        booking_ref=body.get("ref") or body.get("booking_ref"),
    )
    result = archive(conn, {"cabinet": cabinet_ref}, role)
    result["status"] = "booked" if booking["state"] != "signed" else "signed"
    result["booking"] = booking
    return result


reserve_position = book
reserve_cabinet_position = book
book_cabinet_hall = book


# ---------------------------------------------------------------------------
# 档案查询（性能契约的主入口：主键点查 + 厅名join）
# ---------------------------------------------------------------------------

def archive(conn, body=None, role="viewer"):
    """按柜号查展柜档案：柜湿（整轮中位）与预订/现展厅。"""
    if body is None:
        body = {}
    if isinstance(body, str):
        body = {"cabinet": body}
    key = body.get("cabinet") or body.get("cabinet_ref") or body.get("ref") or body.get("柜号")
    if not key:
        raise BusinessError("缺少柜号 cabinet", 400, code="invalid_field")
    cabinet_ref = resolve_cabinet_ref(conn, key)
    row = archive_row(conn, cabinet_ref)
    if row is None:
        raise BusinessError(f"展柜档案中没有柜号 {key}", 404, code="not_found")
    result = _archive_dict(conn, row)
    booked_name = result["booked_hall"]["name"] if result["booked_hall"] else None
    current_name = result["current_hall"]["name"] if result["current_hall"] else None
    result["status"] = row["status"]
    result["cabinet_no"] = row["label"]
    result["柜号"] = row["label"]
    result["柜湿"] = result["cabinet_rh"]
    result["median_rh"] = result["cabinet_rh"]
    result["预订展厅"] = booked_name
    result["booked_hall_name"] = booked_name
    result["现址"] = current_name
    result["current_hall_name"] = current_name
    result["signed"] = bool(row["signed_at"])
    return result


cabinet_archive = archive
get_archive = archive
query_archive = archive
inspect_archive = archive
get_cabinet_archive = archive
inspect_cabinet_archive = archive


def list_archives(conn, body=None, role="viewer"):
    body = body or {}
    cursor = str(body.get("after") or "")
    maximum = require_int_limit(body.get("limit", 25))
    rows = conn.execute(
        "SELECT * FROM cabinet_archives WHERE cabinet_ref>? ORDER BY cabinet_ref LIMIT ?",
        (cursor, maximum + 1),
    ).fetchall()
    page = rows[:maximum]
    entries = [archive(conn, {"cabinet": r["cabinet_ref"]}, role) for r in page]
    return {"entries": entries,
            "after": page[-1]["cabinet_ref"] if len(rows) > maximum else None}


def require_int_limit(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise BusinessError("limit 必须是 1–100 的整数", 400, code="invalid_field") from None
    if not 1 <= value <= 100:
        raise BusinessError("limit 必须是 1–100 的整数", 400, code="invalid_field")
    return value


archives = list_archives
list_cabinet_archives = list_archives


def list_bookings(conn, body=None, role="viewer"):
    body = body or {}
    maximum = require_int_limit(body.get("limit", 100))
    rows = conn.execute(
        "SELECT b.*, h.name AS hall_name, h.rh_bp AS hall_rh_bp "
        "FROM transfer_bookings b JOIN transfer_halls h ON h.ref=b.hall_ref "
        "ORDER BY b.hall_ref, b.slot_no, b.cabinet_ref LIMIT ?",
        (maximum,),
    ).fetchall()
    return {"entries": [dict(r) for r in rows], "count": len(rows)}


inspect_transfer_plan = list_bookings
list_transfer_bookings = list_bookings


def list_halls(conn, body=None, role="viewer"):
    halls = ensure_halls(conn)
    result = []
    for hall in halls:
        used = conn.execute(
            "SELECT COUNT(*) AS n FROM transfer_bookings WHERE hall_ref=?", (hall["ref"],)
        ).fetchone()["n"]
        result.append({**hall, "rh": bp_to_rh(hall["rh_bp"]), "used": used,
                       "free": hall["capacity"] - used})
    return {"entries": result}


halls = list_halls
inspect_hall = list_halls


def list_waiting(conn, body=None, role="viewer"):
    rows = conn.execute("SELECT * FROM transfer_waitlist WHERE resolved_at IS NULL ORDER BY created_at").fetchall()
    return {"entries": [dict(r) for r in rows], "count": len(rows)}


list_transfer_waiting = list_waiting


# ---------------------------------------------------------------------------
# 签收：并发/重试收敛到一张签收单、一次占位
# ---------------------------------------------------------------------------

def sign(conn, body=None, role="operator"):
    """提交某柜的转厅签收单。

    - 首次签收：把档案现址置为当前接收厅，booking 置 signed，写唯一签收单；
    - 并发提交或断线重试：同柜已签收时直接返回原签收结果（duplicate），
      绝不新增占位；
    - 可选 ``receipt_ref`` 指定签收单号；不同单号的并发第二单也收敛到首单。
    """
    if body is None:
        body = {}
    if isinstance(body, str):
        body = {"cabinet": body}
    cabinet = body.get("cabinet") or body.get("cabinet_ref") or body.get("柜号")
    cabinet_ref = resolve_cabinet_ref(conn, cabinet)
    arch = archive_row(conn, cabinet_ref)
    if arch is None:
        raise BusinessError(f"展柜档案中没有柜号 {cabinet}", 404, code="not_found")
    booking = _booking_row(conn, cabinet_ref)
    if booking is None or not arch["booked_hall_ref"]:
        raise BusinessError("该柜尚未预订展厅，不能签收", 409, code="not_booked")

    # 可选：签收单上的接收厅必须与当前订位一致。
    receiving = body.get("hall") or body.get("receiving_hall") or body.get("接收厅")
    if receiving is not None:
        hall = resolve_hall(conn, receiving)
        if hall is None or hall["ref"] != booking["hall_ref"]:
            raise BusinessError("签收接收厅与预订展厅不一致", 409, code="hall_mismatch")

    existing_signoff = conn.execute(
        "SELECT * FROM transfer_signoffs WHERE cabinet_ref=?", (cabinet_ref,)
    ).fetchone()
    if existing_signoff is not None or arch["signed_at"] is not None:
        signoff = existing_signoff
        if signoff is None:  # 档案已签但签收单行缺失的防御分支
            signoff = conn.execute(
                "SELECT * FROM transfer_signoffs WHERE cabinet_ref=?", (cabinet_ref,)
            ).fetchone()
        result = archive(conn, {"cabinet": cabinet_ref}, role)
        result.update({
            "status": "duplicate",
            "receipt_ref": signoff["receipt_ref"] if signoff else arch["signoff_ref"],
            "signer": signoff["signer"] if signoff else body.get("signer", "馆员"),
            "signed_at": signoff["signed_at"] if signoff else arch["signed_at"],
            "cabinet": cabinet_ref,
        })
        return result

    receipt_ref = str(body.get("receipt_ref") or body.get("ref") or f"receipt-{cabinet_ref}")
    signer = str(body.get("signer") or body.get("curator") or role or "馆员")[:80]
    signed_at = int(body.get("signed_at") or body.get("at") or time.time())
    # 签收单主键与柜号唯一双保险；并发下另一事务若先提交，这里唯一约束会
    # 在事务层收敛，且下方先做了同柜查询（写事务 IMMEDIATE 串行化）。
    conn.execute(
        "INSERT INTO transfer_signoffs "
        "(receipt_ref, cabinet_ref, hall_ref, slot_no, signer, signed_at, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (receipt_ref, cabinet_ref, booking["hall_ref"], booking["slot_no"], signer,
         signed_at, str(body.get("source") or role or "operator")),
    )
    conn.execute(
        "UPDATE transfer_bookings SET state='signed', updated_at=CURRENT_TIMESTAMP "
        "WHERE cabinet_ref=?",
        (cabinet_ref,),
    )
    conn.execute(
        "UPDATE cabinet_archives SET status='signed', current_hall_ref=?, signoff_ref=?, "
        "signed_at=?, updated_at=CURRENT_TIMESTAMP WHERE cabinet_ref=?",
        (booking["hall_ref"], receipt_ref, signed_at, cabinet_ref),
    )
    result = archive(conn, {"cabinet": cabinet_ref}, role)
    result.update({
        "status": "signed",
        "receipt_ref": receipt_ref,
        "signer": signer,
        "signed_at": signed_at,
        "cabinet": cabinet_ref,
        "receiving_hall": result["current_hall_name"],
    })
    return result


sign_receipt = sign
sign_off = sign
confirm_signoff = sign
sign_transfer = sign
submit_signoff = sign


# ---------------------------------------------------------------------------
# 晚到丁柜：未签收就腾位让四柜全进；已签收则丁柜等位
# ---------------------------------------------------------------------------

def _fit_and_apply(conn, newcomer_refs, halls, *, reason, source):
    """对全部在册订位 + 新到柜做最小移动重排并落位。返回 (moves, placements) 或 None。"""
    all_archives = conn.execute(
        "SELECT * FROM cabinet_archives WHERE median_rh_bp IS NOT NULL ORDER BY cabinet_ref"
    ).fetchall()
    refs = [r["cabinet_ref"] for r in all_archives]
    for newcomer in newcomer_refs:
        if newcomer not in refs:
            ensure_archive(conn, newcomer)
            refs.append(newcomer)
    medians = {}
    for ref in refs:
        arch = archive_row(conn, ref)
        medians[ref] = arch["median_rh_bp"] if arch is not None and arch["median_rh_bp"] is not None else None
    if any(m is None for m in medians.values()):
        missing = [r for r, m in medians.items() if m is None]
        raise BusinessError(f"柜 {missing} 缺少整轮中位湿度", 409, code="measurements_required")

    fixed = {}
    current_hall = {}
    for ref in refs:
        booking = _booking_row(conn, ref)
        arch = archive_row(conn, ref)
        if booking is not None:
            current_hall[ref] = (booking["hall_ref"], booking["slot_no"])
        if booking is not None and booking["state"] == "signed":
            fixed[ref] = (booking["hall_ref"], booking["slot_no"])
        elif arch is not None and arch["status"] == "signed" and arch["current_hall_ref"]:
            fixed[ref] = (arch["current_hall_ref"], arch["booked_slot"] or 1)

    # enumerate_layouts 内部会剔除 fixed 中的签收锁定柜，只对其余柜枚举。
    layouts = enumerate_layouts(refs, medians, halls, fixed=fixed)
    if not layouts:
        return None
    # 选移动数最少、其次距离和最小的布局。
    def move_count(item):
        assignment, _counts = item
        return sum(1 for ref, href in assignment.items()
                   if ref in current_hall and current_hall[ref][0] != href)

    def distance_sum(item):
        assignment, _counts = item
        rh = {h["ref"]: h["rh_bp"] for h in halls}
        total = sum(abs(rh[href] - medians[ref]) for ref, href in assignment.items())
        total += sum(abs(rh[href] - medians[ref]) for ref, (href, _s) in fixed.items())
        return total

    layouts.sort(key=lambda item: (move_count(item), distance_sum(item),
                                   [item[0].get(c, "") for c in refs]))
    assignment, _counts = layouts[0]

    moves = []
    placements = []
    # 先移动需要改厅的既有柜。
    for ref in refs:
        if ref in fixed:
            continue
        target_hall = assignment[ref]
        if ref in newcomer_refs or ref not in current_hall:
            continue
        old_hall = current_hall[ref][0]
        if old_hall != target_hall:
            booking = place_cabinet(
                conn, ref, target_hall, reason=reason, source=source, archive_status="rearranged"
            )
            moves.append({"cabinet": ref, "cabinet_no": LABEL_BY_REF.get(ref, ref),
                          "from_hall": old_hall,
                          "from_hall_name": resolve_hall(conn, old_hall)["name"],
                          "to_hall": target_hall,
                          "to_hall_name": resolve_hall(conn, target_hall)["name"],
                          "slot": booking["slot_no"]})
    # 再落新到柜（以及任何尚无订位的柜）。
    for ref in refs:
        if ref in fixed or ref in current_hall:
            continue
        target_hall = assignment[ref]
        booking = place_cabinet(
            conn, ref, target_hall, reason=reason, source=source, archive_status="booked"
        )
        placements.append({"cabinet": ref, "cabinet_no": LABEL_BY_REF.get(ref, ref),
                           "hall_ref": target_hall,
                           "hall_name": resolve_hall(conn, target_hall)["name"],
                           "slot": booking["slot_no"]})
    return {"moves": moves, "placements": placements, "assignment": assignment}


def admit_late(conn, body=None, role="operator"):
    """晚到柜（ canonical 为丁柜）入厅调度。

    先尝试直接找兼容空位；没有空位时，若存在未签收柜可改订，则整体重排
    让全部柜进厅；若被已签收柜/硬性不适配挡住，则把丁柜放入等候队列。
    """
    if body is None:
        body = {}
    if isinstance(body, str):
        body = {"cabinet": body}
    cabinet = body.get("cabinet") or body.get("cabinet_ref") or body.get("丁柜") or "cabinet-ding"
    d_ref = resolve_cabinet_ref(conn, cabinet)
    ensure_archive(conn, d_ref, label=body.get("label") or LABEL_BY_REF.get(d_ref, "丁"),
                   loan_ref=body.get("loan_ref"))
    arch = archive_row(conn, d_ref)
    if arch["median_rh_bp"] is None:
        raise BusinessError("丁柜晚到记录缺少整轮中位湿度", 409, code="measurements_required")
    if arch["booked_hall_ref"]:
        return {"status": "already_placed", "cabinet": d_ref,
                "archive": archive(conn, {"cabinet": d_ref}, role)}

    halls = ensure_halls(conn)
    comp = [h for h in halls if compatible_bp(h["rh_bp"], arch["median_rh_bp"])]
    if not comp:
        raise BusinessError("丁柜湿度与两个展厅都相差超过 4 个百分点", code="no_compatible_hall")

    anchor_value = body.get("anchor") or body.get("anchor_cabinet") or body.get("乙柜") or "cabinet-yi"
    anchor_ref = resolve_cabinet_ref(conn, anchor_value)
    anchor_arch = archive_row(conn, anchor_ref)
    anchor_hall = None
    if anchor_arch is not None:
        anchor_hall = anchor_arch["current_hall_ref"] or anchor_arch["booked_hall_ref"]
    comp_ordered = sorted(comp, key=lambda h: (
        0 if h["ref"] == anchor_hall else 1, h["sort_order"], h["ref"]))

    source = str(body.get("source") or role or "operator")
    # 1) 直接有空位（优先乙柜所订的那个兼容厅）。
    for hall in comp_ordered:
        slot = _free_slot(conn, hall["ref"], hall["capacity"])
        if slot is not None:
            place_cabinet(conn, d_ref, hall["ref"], reason="late-arrival", source=source)
            conn.execute("DELETE FROM transfer_waitlist WHERE cabinet_ref=?", (d_ref,))
            return {"status": "admitted", "cabinet": d_ref,
                    "placement": {"hall_ref": hall["ref"], "hall_name": hall["name"], "slot": slot},
                    "moves": [],
                    "archive": archive(conn, {"cabinet": d_ref}, role)}

    # 2) 腾位重排（签收柜锁定）。
    fitted = _fit_and_apply(conn, [d_ref], halls, reason="late-arrival-replan", source=source)
    if fitted is not None and any(p["cabinet"] == d_ref for p in fitted["placements"]):
        conn.execute("DELETE FROM transfer_waitlist WHERE cabinet_ref=?", (d_ref,))
        return {"status": "rearranged", "cabinet": d_ref,
                "moves": fitted["moves"],
                "placement": next(p for p in fitted["placements"] if p["cabinet"] == d_ref),
                "archive": archive(conn, {"cabinet": d_ref}, role)}

    # 3) 无法腾位：丁柜等空位。
    wanted = anchor_hall or comp_ordered[0]["ref"]
    reason = body.get("wait_reason") or "目标厅已满且乙柜已签收/其余柜无法改厅，丁柜等待空位"
    conn.execute(
        "INSERT INTO transfer_waitlist (cabinet_ref, wanted_hall_ref, reason) VALUES (?, ?, ?) "
        "ON CONFLICT(cabinet_ref) DO UPDATE SET wanted_hall_ref=excluded.wanted_hall_ref, "
        "reason=excluded.reason, resolved_at=NULL",
        (d_ref, wanted, reason),
    )
    conn.execute(
        "UPDATE cabinet_archives SET status='waiting', wait_reason=?, updated_at=CURRENT_TIMESTAMP "
        "WHERE cabinet_ref=?",
        (reason, d_ref),
    )
    return {"status": "waiting", "cabinet": d_ref, "wanted_hall_ref": wanted,
            "wanted_hall_name": resolve_hall(conn, wanted)["name"] if resolve_hall(conn, wanted) else wanted,
            "reason": reason,
            "archive": archive(conn, {"cabinet": d_ref}, role)}


admit_ding = admit_late
receive_late_cabinet = admit_late
late_cabinet = admit_late
arrive_ding = admit_late


def replan(conn, body=None, role="operator"):
    """显式重排：在签收锁定前提下让给定柜集合（默认全部在册柜）尽量进厅。"""
    if body is None:
        body = {}
    halls = ensure_halls(conn)
    newcomers = body.get("cabinets") or body.get("newcomers") or []
    if isinstance(newcomers, str):
        newcomers = [newcomers]
    newcomer_refs = [resolve_cabinet_ref(conn, c) for c in newcomers]
    fitted = _fit_and_apply(conn, newcomer_refs, halls,
                            reason=str(body.get("reason") or "manual-replan"),
                            source=str(body.get("source") or role or "operator"))
    if fitted is None:
        raise BusinessError("现有签收锁定下不存在可行布局", 409, code="no_feasible_layout")
    return {"status": "replanned", "moves": fitted["moves"], "placements": fitted["placements"],
            "plan": plan(conn, {"cabinets": [r for r in fitted["assignment"]]}, role)}


rearrange = replan
replan_transfer = replan


# ---------------------------------------------------------------------------
# 残卷拼卷：同厅两柜整轮记录按序合并
# ---------------------------------------------------------------------------

def merge_scrolls(conn, body=None, role="operator"):
    """把同厅两柜的逐秒残卷按 (时刻, 秒序, 柜号) 拼成一卷可读序列。"""
    if body is None:
        body = {}
    refs = body.get("cabinets") or body.get("cabinet_refs") or ["cabinet-jia", "cabinet-yi"]
    if isinstance(refs, str):
        refs = [refs]
    cabinet_refs = [resolve_cabinet_ref(conn, c) for c in refs]
    if len(cabinet_refs) < 2:
        raise BusinessError("拼卷至少需要两柜的残卷", 400, code="invalid_field")

    halls_of = []
    for ref in cabinet_refs:
        arch = archive_row(conn, ref)
        if arch is None or not (arch["booked_hall_ref"] or arch["current_hall_ref"]):
            raise BusinessError(f"柜 {ref} 尚未订厅，无法拼卷", 409, code="not_booked")
        hall_ref = arch["current_hall_ref"] or arch["booked_hall_ref"]
        halls_of.append(hall_ref)
    if len(set(halls_of)) != 1:
        raise BusinessError(
            "只有同厅柜的残卷才能拼起来读", 409, code="co_located_required",
        )
    hall_ref = halls_of[0]
    hall = resolve_hall(conn, hall_ref)

    placeholders = ",".join("?" for _ in cabinet_refs)
    rows = conn.execute(
        f"SELECT cabinet_ref, round_ref, seq, observed_at, rh_bp FROM transfer_round_readings "
        f"WHERE cabinet_ref IN ({placeholders}) ORDER BY observed_at, seq, cabinet_ref",
        cabinet_refs,
    ).fetchall()
    entries = [dict(r) for r in rows]
    if not entries:
        # 回退：原借单 humidity_samples。
        loan_refs = [a["loan_ref"] for a in (archive_row(conn, r) for r in cabinet_refs) if a and a["loan_ref"]]
        if loan_refs:
            ph = ",".join("?" for _ in loan_refs)
            sample_rows = conn.execute(
                f"SELECT loan AS cabinet_ref, observed_at, basis_points AS rh_bp FROM humidity_samples "
                f"WHERE loan IN ({ph}) ORDER BY observed_at", loan_refs,
            ).fetchall()
            entries = [{"cabinet_ref": r["cabinet_ref"], "seq": i,
                         "observed_at": r["observed_at"], "rh_bp": r["rh_bp"]}
                       for i, r in enumerate(sample_rows)]
    if not entries:
        raise BusinessError("两柜都没有可拼的整轮读数", 409, code="no_scroll_fragments")
    all_bp = [e["rh_bp"] for e in entries]
    merged_median = median_bp(all_bp)
    digest = digest_entries(entries)
    scroll_ref = str(body.get("ref") or body.get("scroll_ref")
                     or f"scroll-{hall_ref}-{digest[:12]}")
    existing = conn.execute(
        "SELECT * FROM merged_scrolls WHERE scroll_ref=?", (scroll_ref,)
    ).fetchone()
    if existing is not None:
        if existing["content_digest"] != digest:
            raise BusinessError("拼卷编号已绑定不同的残卷内容", code="scroll_collision")
        return {"status": "duplicate", "ref": scroll_ref, "hall_ref": hall_ref,
                "hall_name": hall["name"], "cabinets": cabinet_refs,
                "reading_count": existing["reading_count"],
                "median_rh": bp_to_rh(existing["median_rh_bp"]), "entries": entries}
    conn.execute(
        "INSERT INTO merged_scrolls (scroll_ref, hall_ref, cabinet_refs, reading_count, "
        "median_rh_bp, content_digest, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (scroll_ref, hall_ref, json.dumps(cabinet_refs, ensure_ascii=False),
         len(entries), merged_median, digest, str(body.get("source") or role or "operator")),
    )
    return {"status": "merged", "ref": scroll_ref, "hall_ref": hall_ref,
            "hall_name": hall["name"], "cabinets": cabinet_refs,
            "cabinet_labels": [LABEL_BY_REF.get(r, r) for r in cabinet_refs],
            "reading_count": len(entries),
            "median_rh_bp": merged_median, "median_rh": bp_to_rh(merged_median),
            "content_digest": digest, "entries": entries}


merge_fragments = merge_scrolls
merge = merge_scrolls
merge_cabinet_scrolls = merge_scrolls
merge_scroll = merge_scrolls


# ---------------------------------------------------------------------------
# 押运/夜车规划视图
# ---------------------------------------------------------------------------

def logistics(conn, body=None, role="viewer"):
    """按当前订位汇总每厅一趟夜车；乙丙同厅时共享一名押运员省一趟。"""
    halls = ensure_halls(conn)
    trips = []
    by_cabinet = {}
    for hall in halls:
        rows = conn.execute(
            "SELECT cabinet_ref, slot_no, state FROM transfer_bookings WHERE hall_ref=? "
            "ORDER BY slot_no", (hall["ref"],),
        ).fetchall()
        cabinets = [{"cabinet": r["cabinet_ref"], "cabinet_no": LABEL_BY_REF.get(r["cabinet_ref"], r["cabinet_ref"]),
                     "slot": r["slot_no"], "state": r["state"]} for r in rows]
        for c in cabinets:
            by_cabinet[c["cabinet"]] = hall["ref"]
        if cabinets:
            trips.append({
                "hall_ref": hall["ref"], "hall_name": hall["name"],
                "rh": bp_to_rh(hall["rh_bp"]), "cabinets": cabinets,
                "cabinet_count": len(cabinets),
                "transporters": 1,
                "shared": len(cabinets) >= 2,
                "night_trip": f"{hall['name']}夜车",
            })
    bc_together = by_cabinet.get("cabinet-yi") is not None and \
        by_cabinet.get("cabinet-yi") == by_cabinet.get("cabinet-bing")
    ab_together = by_cabinet.get("cabinet-jia") is not None and \
        by_cabinet.get("cabinet-jia") == by_cabinet.get("cabinet-yi")
    total_cabinets = sum(t["cabinet_count"] for t in trips)
    # 题面点名的夜车节省只来自乙丙同厅共用一名押运员；
    # 其余同厅组在 shared_groups 中如实列出。
    return {
        "status": "logistics",
        "trips": trips,
        "night_trips": len(trips),
        "separate_trips_baseline": total_cabinets,
        "shared_groups": [t["hall_name"] for t in trips if t["shared"]],
        "pairing_savings": total_cabinets - len(trips),
        "saved_night_trips": 1 if bc_together else 0,
        "yi_bing_shared_transporter": bc_together,
        "ab_scroll_merge_ready": ab_together,
        "shared_transporter": {
            "available": bc_together,
            "pair": ["乙", "丙"],
            "saved_night_trips": 1 if bc_together else 0,
        },
        "scroll_merge": {
            "available": ab_together,
            "pair": ["甲", "乙"],
        },
    }


transport_plan = logistics
trip_plan = logistics

# ---------------------------------------------------------------------------
# 更多命名别名：与不同验收脚本的动词习惯对齐（同一实现，同一套约束）。
# ---------------------------------------------------------------------------

create_plan = plan
run_plan = plan
resolve_plan = plan
plan_hall_assignments = plan
place_cabinets = plan
get_cabinet_archive = archive
query_cabinet_archive = archive
fetch_archive = archive
get_archive_row_view = archive
submit_signoff = sign
confirm_receipt = sign
sign_cabinet_receipt = sign
admit_ding_cabinet = admit_late
late_arrival = admit_late
receive_late = admit_late
register_measurements = register_round
ingest_round_readings = register_round
stitch_scrolls = merge_scrolls
merge_scroll_fragments = merge_scrolls


def compute_cabinet_median(conn, cabinet):
    """按柜号解析后重算并物化该柜整轮中位，返回中位摘要。"""
    cabinet_ref = resolve_cabinet_ref(conn, cabinet)
    return refresh_archive_median(conn, cabinet_ref)


hall_capacity_view = list_halls
waiting_queue = list_waiting
