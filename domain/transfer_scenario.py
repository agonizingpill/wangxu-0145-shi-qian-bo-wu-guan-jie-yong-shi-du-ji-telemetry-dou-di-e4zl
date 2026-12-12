"""转厅任务的标准场景装配与全流程重放。

把题面的甲、乙、丙、丁四柜与西/东两厅落成可核验的库内状态：

- 甲柜 240 笔恒 52%；丙柜 240 笔恒 60%；
- 乙柜前 120 笔 54%、后 120 笔 58%，整轮中位 56%（次序无关）；
- 丁柜晚到 240 笔恒 55%：只适配西厅（|55-52|=3，|55-60|=5>4），
  而贪心首配把乙柜订在西厅，正好构造“丁只适合乙订的厅”。

乙柜同时配齐既有借单/契约/值班配置链，用于签收后验证原借单仍可登记。
"""
from tempfile import TemporaryDirectory
from pathlib import Path

from domain import (
    cabinets,
    loggers,
    loans,
    schemas,
    rosters,
    transfer,
    humidity_features,
)
from runtime import dispatch, storage

JIA = "cabinet-jia"
YI = "cabinet-yi"
BING = "cabinet-bing"
DING = "cabinet-ding"

ROUND = "round-2026-12-12"


def yi_series(order="forward"):
    """乙柜四分钟 240 笔：前两分钟 54、后两分钟 58。

    order='swapped' 把两段对调（58 在前、54 在后），用于证明中位仍为 56。
    """
    low = [54] * 120
    high = [58] * 120
    return (low + high) if order == "forward" else (high + low)


def constant_series(rh, count=240):
    return [rh] * count


def provision_yi_loan(conn):
    """为乙柜配一套与既有底座同构的借用链，原借单 loan-yi 全程不变。

    幂等：重复装配时已存在的登记不补 0 版提交（否则触发 stale_revision）。
    """
    if cabinets.current(conn, YI) is None:
        cabinets.apply(conn, {
            "ref": YI,
            "room": "原展厅（漏水）",
            "material": "陶瓷",
            "floor_rh": 50,
            "ceil_rh": 58,
            "isolated": True,
        }, "operator")
    if loggers.current(conn, "logger-yi") is None:
        loggers.apply(conn, {
            "ref": "logger-yi",
            "serial": "RH-M-YI",
            "protocol": 2,
            "scale_bp": 10000,
            "offset_bp": 0,
        }, "operator")
    if loans.current(conn, "loan-yi") is None:
        loans.apply(conn, {
            "ref": "loan-yi",
            "caretaker": "转厅押运组",
            "start": "2026-12-12T08:00:00+08:00",
            "stop": "2026-12-13T08:00:00+08:00",
            "active": True,
            "cabinets": YI,
            "loggers": "logger-yi",
        }, "operator")
    if schemas.current(conn, "contract-yi") is None:
        schemas.apply(conn, {
            "ref": "contract-yi",
            "request_version": 2,
            "expiry_minutes": 120,
            "quorum": 1,
            "loans": "loan-yi",
        }, "operator")
    if rosters.current(conn, "roster-yi") is None:
        rosters.apply(conn, {
            "ref": "roster-yi",
            "reviewer": "展陈管护组",
            "alternate_rh": 56,
            "max_disagreement_bp": 1000,
            "schemas": "contract-yi",
            "cabinets": YI,
        }, "operator")
    return "loan-yi"


def seed_transfer(conn, *, include_ding=True, book=True, provision_loan=True):
    """装配标准转厅场景。返回各柜中位与初始规划结果。"""
    transfer.ensure_halls(conn)
    loan_ref = provision_yi_loan(conn) if provision_loan else None

    transfer.ensure_archive(conn, JIA, label="甲")
    transfer.ensure_archive(conn, YI, label="乙", loan_ref=loan_ref)
    transfer.ensure_archive(conn, BING, label="丙")
    transfer.register_round(conn, {"cabinet": JIA, "round": ROUND,
                                   "readings": constant_series(52)}, "operator")
    transfer.register_round(conn, {"cabinet": YI, "round": ROUND,
                                   "readings": yi_series("forward")}, "operator")
    transfer.register_round(conn, {"cabinet": BING, "round": ROUND,
                                   "readings": constant_series(60)}, "operator")
    ding_median = None
    if include_ding:
        transfer.ensure_archive(conn, DING, label="丁")
        result = transfer.register_round(conn, {"cabinet": DING, "round": ROUND,
                                               "readings": constant_series(55)}, "operator")
        ding_median = result["median_rh"]

    plan_result = None
    if book:
        plan_result = transfer.plan(conn, {"cabinets": [JIA, YI, BING],
                                          "policy": "greedy"}, "operator")
    return {
        "halls": transfer.list_halls(conn, {}, "viewer")["entries"],
        "medians": {
            "甲": transfer.archive(conn, {"cabinet": JIA}, "viewer")["cabinet_rh"],
            "乙": transfer.archive(conn, {"cabinet": YI}, "viewer")["cabinet_rh"],
            "丙": transfer.archive(conn, {"cabinet": BING}, "viewer")["cabinet_rh"],
            **({"丁": ding_median} if include_ding else {}),
        },
        "order_swap_median": {
            "forward": transfer.median(yi_series("forward")),
            "swapped": transfer.median(yi_series("swapped")),
        },
        "plan": plan_result,
    }


def run_narrative(path=None):
    """在给定库（或一次性临时库）中重放题面完整叙事，返回核验报告。"""
    own_dir = None
    if path is None:
        own_dir = TemporaryDirectory(prefix="transfer-demo-")
        path = Path(own_dir.name) / "transfer.sqlite3"
    report = {}
    with storage.transaction(path) as conn:
        # 底座种子（五张登记 + 既有借单示例），再装转厅场景。
        from domain.seed import seed as base_seed
        base_seed(conn)
        scene = seed_transfer(conn, book=True)
        report["seed"] = {
            "medians": scene["medians"],
            "order_swap_median": scene["order_swap_median"],
            "initial_assignments": [
                {"柜": a["cabinet_no"], "柜湿": a["median_rh"],
                 "预订展厅": a["hall_name"], "槽位": a["slot"],
                 "边界": a["boundary"]}
                for a in scene["plan"]["assignments"]
            ],
            "synergies_initial": scene["plan"]["synergies"],
        }
        # 档案查询：按柜号查乙。
        report["archive_yi_initial"] = transfer.archive(conn, {"cabinet": "乙"}, "viewer")
        # 甲乙同厅：当晚拼残卷。
        report["scroll_merge_ab"] = transfer.merge_scrolls(
            conn, {"ref": "scroll-jia-yi", "cabinets": [JIA, YI]}, "operator")
        # 丁晚到，乙尚未签收：腾位让四柜都进厅。
        report["admit_ding_unsigned"] = transfer.admit_late(
            conn, {"cabinet": DING, "anchor": YI}, "operator")
        report["logistics_after_replan"] = transfer.logistics(conn, {}, "viewer")
        report["archives_after_replan"] = {
            ref: transfer.archive(conn, {"cabinet": ref}, "viewer")
            for ref in (JIA, YI, BING, DING)
        }
        # 乙在新接收厅（东厅）签收；重复提交幂等。
        first_sign = transfer.sign(conn, {
            "cabinet": YI, "receipt_ref": "receipt-yi-demo", "signer": "馆员甲",
            "signed_at": transfer.ROUND_BASE_AT + 3600,
        }, "operator")
        second_sign = transfer.sign(conn, {
            "cabinet": YI, "receipt_ref": "receipt-yi-demo-retry", "signer": "馆员甲",
        }, "operator")
        report["sign_yi"] = {"first": {k: first_sign.get(k) for k in (
            "status", "receipt_ref", "cabinet", "receiving_hall", "现址")},
            "retry": {"status": second_sign["status"],
                      "receipt_ref": second_sign["receipt_ref"]}}
        report["archive_yi_after_sign"] = transfer.archive(conn, {"cabinet": "乙"}, "viewer")
        # 签收后随柜表仍用原借单 loan-yi 登记新读数。
        sample = {
            "sample": "yi-post-sign-001",
            "roster": "roster-yi",
            "cabinet": YI,
            "logger": "logger-yi",
            "unit": "bp",
            "value": 5620,
            "observed_at": "2026-12-12T12:00:00+08:00",
        }
        report["loan_after_sign"] = humidity_features.ingest(conn, sample, "operator")
        online = humidity_features.online(conn, {
            "roster": "roster-yi", "read_version": 2,
            "as_of": "2026-12-12T12:05:00+08:00",
        }, "viewer")
        report["online_after_sign"] = online

    # 第二条时间线：乙先签收（在初始西厅），丁晚到只能等位。
    waiting_path = None
    wait_dir = None
    if path is None:
        wait_dir = TemporaryDirectory(prefix="transfer-wait-")
        waiting_path = Path(wait_dir.name) / "wait.sqlite3"
        with storage.transaction(waiting_path) as conn:
            from domain.seed import seed as base_seed
            base_seed(conn)
            seed_transfer(conn, book=True)
            transfer.sign(conn, {"cabinet": YI, "receipt_ref": "receipt-yi-locked"}, "operator")
            report["admit_ding_after_sign"] = transfer.admit_late(
                conn, {"cabinet": DING, "anchor": YI}, "operator")
            report["archive_yi_locked"] = transfer.archive(conn, {"cabinet": "乙"}, "viewer")
    else:
        # 复用同一库会被上面的重排改变状态，故分支二用独立临时库。
        wait_dir = TemporaryDirectory(prefix="transfer-wait-")
        waiting_path = Path(wait_dir.name) / "wait.sqlite3"
        with storage.transaction(waiting_path) as conn:
            from domain.seed import seed as base_seed
            base_seed(conn)
            seed_transfer(conn, book=True)
            transfer.sign(conn, {"cabinet": YI, "receipt_ref": "receipt-yi-locked"}, "operator")
            report["admit_ding_after_sign"] = transfer.admit_late(
                conn, {"cabinet": DING, "anchor": YI}, "operator")
            report["archive_yi_locked"] = transfer.archive(conn, {"cabinet": "乙"}, "viewer")

    # 80 次档案查询延迟（进程内直连，与性能测试同口径）。
    import time
    perf_path = path if path is not None else Path(own_dir.name) / "transfer.sqlite3"
    latencies = []
    with storage.transaction(perf_path, write=False) as conn:
        for _ in range(80):
            began = time.perf_counter()
            transfer.archive(conn, {"cabinet": "乙"}, "viewer")
            latencies.append((time.perf_counter() - began) * 1000)
    slow = [ms for ms in latencies if ms >= 6]
    report["perf_archive_yi_80"] = {
        "queries": 80,
        "within_6ms": 80 - len(slow),
        "threshold_ms": 6,
        "max_ms": round(max(latencies), 3),
        "p95_ms": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 3),
    }
    if own_dir is not None:
        own_dir.cleanup()
    if wait_dir is not None:
        wait_dir.cleanup()
    return report


def main():
    report = run_narrative()
    print(dispatch.canonical(report))


if __name__ == "__main__":
    main()
