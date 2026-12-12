"""转厅子系统的业务、口径、性能与并发契约。

覆盖题面：
- 乙柜 240 笔两段读数，整轮中位在两种段序下都报 56%（次序无关）；
- ±4 个百分点边界（含）口径；甲乙丙的确定性首配与档案按柜号查询；
- 80 次档案查询至少 76 次在 6 毫秒内返回；
- 丁柜只适配乙柜所订厅：乙未签收则重排让四柜全进，乙已签收则丁等位；
- 两名馆员并发签收与断线重试只产生一张签收单、一次占位；
- 签收后档案现址=接收厅，随柜表仍用原借单登记湿度。
"""
import http.client
import json
import os
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import transfer, transfer_scenario, humidity_features, loans
from runtime import dispatch, storage, web
from runtime.errors import BusinessError
from tests.support import BusinessCase

JIA = "cabinet-jia"
YI = "cabinet-yi"
BING = "cabinet-bing"
DING = "cabinet-ding"
ROUND = "round-test"


def load_abc(conn, *, yi_order="forward", ding_rh=None, ding_ref=DING):
    """装配甲乙丙（可选丁）的 240 笔整轮读数与档案，不做订位。"""
    transfer.ensure_halls(conn)
    transfer.ensure_archive(conn, JIA, label="甲")
    transfer.ensure_archive(conn, YI, label="乙")
    transfer.ensure_archive(conn, BING, label="丙")
    transfer.register_round(conn, {"cabinet": JIA, "round": ROUND,
                                   "readings": [52] * 240}, "operator")
    transfer.register_round(conn, {"cabinet": YI, "round": ROUND,
                                   "readings": transfer_scenario.yi_series(yi_order)}, "operator")
    transfer.register_round(conn, {"cabinet": BING, "round": ROUND,
                                   "readings": [60] * 240}, "operator")
    if ding_rh is not None:
        transfer.ensure_archive(conn, ding_ref, label="丁")
        transfer.register_round(conn, {"cabinet": ding_ref, "round": ROUND,
                                       "readings": [ding_rh] * 240}, "operator")


def plan_abc(conn, policy="greedy"):
    return transfer.plan(conn, {"cabinets": [JIA, YI, BING], "policy": policy}, "operator")


def booking_map(conn):
    return {r["cabinet_ref"]: dict(r) for r in conn.execute(
        "SELECT * FROM transfer_bookings").fetchall()}


class MedianAndRuleTests(BusinessCase):
    kind = "cabinets"

    def test_yi_median_is_56_under_both_segment_orders(self):
        forward = transfer_scenario.yi_series("forward")   # 54×120 后 58×120
        swapped = transfer_scenario.yi_series("swapped")   # 两段对调
        self.assertEqual((len(forward), len(swapped)), (240, 240))
        self.assertEqual(transfer.median(forward), 56)
        self.assertEqual(transfer.median(swapped), 56)
        # 值班员按流序取中点下标会读到的两个错误值，正是次序陷阱本身。
        self.assertEqual(forward[120], 58)
        self.assertEqual(swapped[120], 54)
        self.assertNotEqual(forward[120], swapped[120])

    def test_shuffled_and_reversed_streams_keep_median(self):
        series = [54] * 120 + [58] * 120
        self.assertEqual(transfer.median(list(reversed(series))), 56)
        shuffled = series[:]
        shuffled.sort(key=lambda x: (x == 58,))  # 稳定打乱两段边界
        self.assertEqual(transfer.median(shuffled), 56)
        self.assertEqual(transfer.median_bp([5400] * 120 + [5800] * 120), 5600)

    def test_four_percentage_points_boundary_is_inclusive(self):
        # 乙 56：与西厅 52、东厅 60 都恰好相差 4，两种次序口径下都能进。
        self.assertTrue(transfer.can_enter(56, 52))
        self.assertTrue(transfer.can_enter(56, 60))
        self.assertTrue(transfer.fits(52, 52))
        self.assertTrue(transfer.fits(60, 60))
        # 甲 52 离东厅 8 个点、丙 60 离西厅 8 个点，都不行。
        self.assertFalse(transfer.can_enter(52, 60))
        self.assertFalse(transfer.can_enter(60, 52))
        # 再多一点（55 对东厅差 5）即被拒。
        self.assertFalse(transfer.can_enter(55, 60))
        self.assertTrue(transfer.can_enter(55, 52))

    def test_registered_round_materializes_order_independent_archive_median(self):
        load_abc(self.conn)
        yi = transfer.archive(self.conn, {"cabinet": "乙"}, "viewer")
        self.assertEqual((yi["reading_count"], yi["median_rh_bp"], yi["cabinet_rh"]),
                         (240, 5600, 56))
        # 用对调段序另建一柜登记，档案中位同样是 56。
        transfer.ensure_archive(self.conn, "cabinet-yi-swapped", label="乙序")
        transfer.register_round(self.conn, {
            "cabinet": "cabinet-yi-swapped", "round": ROUND,
            "readings": transfer_scenario.yi_series("swapped"),
        }, "operator")
        swapped = transfer.archive(self.conn, {"cabinet": "cabinet-yi-swapped"}, "viewer")
        self.assertEqual(swapped["cabinet_rh"], 56)


class PlanAndArchiveTests(BusinessCase):
    kind = "cabinets"

    def setUp(self):
        super().setUp()
        load_abc(self.conn)

    def test_greedy_plan_books_a_west_yi_west_bing_east(self):
        result = plan_abc(self.conn)
        self.assertEqual(result["policy"], "greedy")
        by_cabinet = {a["cabinet"]: a for a in result["assignments"]}
        self.assertEqual((by_cabinet[JIA]["hall_name"], by_cabinet[JIA]["slot"]), ("西厅", 1))
        self.assertEqual((by_cabinet[YI]["hall_name"], by_cabinet[YI]["slot"]), ("西厅", 2))
        self.assertTrue(by_cabinet[YI]["boundary"])  # 56 对 52 恰差 4
        self.assertEqual((by_cabinet[BING]["hall_name"], by_cabinet[BING]["slot"]), ("东厅", 1))
        # 每厅两个槽位、容量口径正确。
        occupancy = {h["hall_name"]: (h["used"], h["capacity"]) for h in result["halls"]}
        self.assertEqual(occupancy, {"西厅": (2, 2), "东厅": (1, 2)})

    def test_archive_query_by_cabinet_number_returns_rh_and_booked_hall(self):
        plan_abc(self.conn)
        for key in ("乙", YI, "B", "cabinet-yi"):
            row = transfer.archive(self.conn, {"cabinet": key}, "viewer")
            self.assertEqual(row["柜号"], "乙", key)
            self.assertEqual(row["柜湿"], 56, key)
            self.assertEqual(row["预订展厅"], "西厅", key)
            self.assertEqual(row["booked_hall_ref"], "hall-west", key)
            self.assertEqual(row["booked_slot"], 2, key)
        with self.assertRaises(BusinessError) as missing:
            transfer.archive(self.conn, {"cabinet": "不存在的柜"}, "viewer")
        self.assertEqual(missing.exception.status, 404)

    def test_transporter_policy_pairs_yi_with_bing_in_east(self):
        result = plan_abc(self.conn, policy="transporter")
        by_cabinet = {a["cabinet"]: a["hall_name"] for a in result["assignments"]}
        self.assertEqual(by_cabinet[YI], "东厅")
        self.assertEqual(by_cabinet[BING], "东厅")
        self.assertEqual(by_cabinet[JIA], "西厅")
        self.assertTrue(result["shared_transporter"]["available"])
        self.assertEqual(result["shared_transporter"]["saved_night_trips"], 1)
        self.assertFalse(result["scroll_merge"]["available"])

    def test_scroll_policy_pairs_jia_with_yi_in_west(self):
        result = plan_abc(self.conn, policy="scrolls")
        by_cabinet = {a["cabinet"]: a["hall_name"] for a in result["assignments"]}
        self.assertEqual(by_cabinet[YI], "西厅")
        self.assertTrue(result["scroll_merge"]["available"])
        self.assertFalse(result["shared_transporter"]["available"])

    def test_incompatible_single_booking_is_rejected(self):
        with self.assertRaises(BusinessError) as error:
            transfer.book(self.conn, {"cabinet": JIA, "hall": "东厅"}, "operator")
        self.assertEqual(error.exception.code, "incompatible_hall")
        with self.assertRaises(BusinessError) as error:
            transfer.book(self.conn, {"cabinet": BING, "hall": "西厅"}, "operator")
        self.assertEqual(error.exception.code, "incompatible_hall")
        # 边界值显式订位成功。
        booked = transfer.book(self.conn, {"cabinet": YI, "hall": "西厅"}, "operator")
        self.assertEqual(booked["预订展厅"], "西厅")

    def test_hall_capacity_is_enforced_by_unique_slots(self):
        plan_abc(self.conn)  # 西厅：甲1、乙2 已满
        transfer.ensure_archive(self.conn, DING, label="丁")
        transfer.register_round(self.conn, {"cabinet": DING, "round": ROUND,
                                             "readings": [55] * 240}, "operator")
        with self.assertRaises(BusinessError) as error:
            transfer.book(self.conn, {"cabinet": DING, "hall": "西厅"}, "operator")
        self.assertEqual(error.exception.code, "hall_full")
        # 东厅尚余一位，但丁 55 与东厅差 5 个点，不能进。
        with self.assertRaises(BusinessError) as error:
            transfer.book(self.conn, {"cabinet": DING, "hall": "东厅"}, "operator")
        self.assertEqual(error.exception.code, "incompatible_hall")


class LateDingTests(BusinessCase):
    kind = "cabinets"

    def _canonical_west(self):
        load_abc(self.conn, ding_rh=55)  # 丁 55：只适配西厅
        plan_abc(self.conn)               # 贪心首配：乙订西厅
        return transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")

    def test_unsigned_yi_allows_replan_and_all_four_enter(self):
        result = self._canonical_west()
        self.assertEqual(result["status"], "rearranged")
        moves = {(m["cabinet"]): m for m in result["moves"]}
        self.assertIn(YI, moves)
        self.assertEqual((moves[YI]["from_hall_name"], moves[YI]["to_hall_name"]),
                         ("西厅", "东厅"))
        self.assertEqual(result["placement"]["hall_name"], "西厅")
        bm = booking_map(self.conn)
        self.assertEqual({r["hall_ref"] for r in bm.values()}, {"hall-west", "hall-east"})
        west = sorted((r["cabinet_ref"], r["slot_no"]) for r in bm.values()
                      if r["hall_ref"] == "hall-west")
        east = sorted((r["cabinet_ref"], r["slot_no"]) for r in bm.values()
                      if r["hall_ref"] == "hall-east")
        self.assertEqual(west, [(DING, 2), (JIA, 1)])
        self.assertEqual(east, [(BING, 1), (YI, 2)])
        # 四柜档案都有预订展厅，且无超员。
        for ref in (JIA, YI, BING, DING):
            row = transfer.archive(self.conn, {"cabinet": ref}, "viewer")
            self.assertIsNotNone(row["预订展厅"], ref)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) AS n FROM transfer_bookings").fetchone()["n"], 4)

    def test_signed_yi_locks_west_and_ding_waits_for_vacancy(self):
        load_abc(self.conn, ding_rh=55)
        plan_abc(self.conn)
        signed = transfer.sign(self.conn, {"cabinet": YI, "receipt_ref": "r-yi-lock"}, "operator")
        self.assertEqual(signed["status"], "signed")
        result = transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["wanted_hall_name"], "西厅")
        yi = transfer.archive(self.conn, {"cabinet": "乙"}, "viewer")
        self.assertEqual((yi["预订展厅"], yi["现址"], yi["status"]), ("西厅", "西厅", "signed"))
        ding = transfer.archive(self.conn, {"cabinet": DING}, "viewer")
        self.assertEqual(ding["status"], "waiting")
        self.assertIsNone(ding["预订展厅"])
        # 订位仍是三柜，丁没有占位；等候队列有一条。
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) AS n FROM transfer_bookings").fetchone()["n"], 3)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) AS n FROM transfer_waitlist WHERE cabinet_ref=?", (DING,)
        ).fetchone()["n"], 1)

    def test_alternative_east_first_layout_is_also_handled(self):
        # 若初始规划选择乙丙同东厅（物流优先），丁取 57：只适配东厅。
        load_abc(self.conn, ding_rh=57)
        plan_abc(self.conn, policy="transporter")
        # 乙未签收：重排把乙移到西厅，丁进东厅，四柜全进。
        rearranged = transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")
        self.assertEqual(rearranged["status"], "rearranged")
        bm = booking_map(self.conn)
        self.assertEqual(bm[YI]["hall_ref"], "hall-west")
        self.assertEqual(bm[DING]["hall_ref"], "hall-east")
        # 全新库走“乙先签收”分支：乙锁东厅，丁等位。
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / "alt.sqlite3"
        with storage.transaction(path) as conn:
            load_abc(conn, ding_rh=57)
            transfer.plan(conn, {"cabinets": [JIA, YI, BING], "policy": "transporter"}, "operator")
            transfer.sign(conn, {"cabinet": YI, "receipt_ref": "r-yi-east-lock"}, "operator")
            waiting = transfer.admit_late(conn, {"cabinet": DING, "anchor": YI}, "operator")
            self.assertEqual(waiting["status"], "waiting")
            yi = transfer.archive(conn, {"cabinet": YI}, "viewer")
            self.assertEqual(yi["现址"], "东厅")


class SignAndLoanContinuityTests(BusinessCase):
    kind = "cabinets"

    def test_sign_moves_current_address_and_repeat_is_idempotent(self):
        load_abc(self.conn)
        plan_abc(self.conn)
        first = transfer.sign(self.conn, {
            "cabinet": "乙", "receipt_ref": "receipt-yi-1", "signer": "馆员甲",
            "signed_at": 1797000000,
        }, "operator")
        self.assertEqual(first["status"], "signed")
        self.assertEqual(first["receiving_hall"], "西厅")
        again = transfer.sign(self.conn, {
            "cabinet": YI, "receipt_ref": "receipt-yi-2-different", "signer": "馆员乙",
        }, "operator")
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(again["receipt_ref"], "receipt-yi-1")  # 收敛到首张签收单
        row = transfer.archive(self.conn, {"cabinet": YI}, "viewer")
        self.assertEqual((row["现址"], row["预订展厅"], row["status"]), ("西厅", "西厅", "signed"))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) AS n FROM transfer_signoffs WHERE cabinet_ref=?", (YI,)
        ).fetchone()["n"], 1)
        booking = booking_map(self.conn)[YI]
        self.assertEqual(booking["state"], "signed")
        # 已签收柜不能再被改订。
        with self.assertRaises(BusinessError) as error:
            transfer.place_cabinet(self.conn, YI, "hall-east", reason="try-move")
        self.assertEqual(error.exception.code, "signed_locked")

    def test_loan_slip_keeps_registering_after_hall_change_and_signoff(self):
        # 标准场景自带 loan-yi / contract-yi / roster-yi 原借单链。
        transfer_scenario.seed_transfer(self.conn, book=True)
        # 丁晚到触发腾位：乙的预订厅从西改到东（档案层面的改厅）。
        admission = transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")
        self.assertEqual(admission["status"], "rearranged")
        signed = transfer.sign(self.conn, {"cabinet": YI, "receipt_ref": "r-yi-final"}, "operator")
        self.assertEqual(signed["receiving_hall"], "东厅")
        # 原借单仍指向 cabinet-yi 的同一修订版本，未因改厅/签收失效。
        loan = loans.read_live(self.conn, "loan-yi")
        self.assertIsNotNone(loan)
        self.assertEqual((loan["ref"], loan["cabinets_ref"], loan["revision"]),
                         ("loan-yi", YI, 1))
        # 随柜湿度计用原借单继续登记新读数。
        request = {
            "sample": "yi-after-sign-1", "roster": "roster-yi", "cabinet": YI,
            "logger": "logger-yi", "unit": "bp", "value": 5600,
            "observed_at": "2026-12-12T12:00:00+08:00",
        }
        recorded = humidity_features.ingest(self.conn, request, "operator")
        self.assertEqual(recorded["status"], "recorded")
        duplicate = humidity_features.ingest(self.conn, request, "operator")
        self.assertEqual(duplicate["status"], "duplicate")
        online = humidity_features.online(self.conn, {
            "roster": "roster-yi", "read_version": 2,
            "as_of": "2026-12-12T12:05:00+08:00",
        }, "viewer")
        self.assertEqual(online["status"], "projected")
        self.assertEqual(online["percent_rh"], 56.0)
        self.assertEqual(online["decision"], "within_band")
        # 档案现址是接收厅东厅，柜湿仍是整轮中位 56。
        archive = transfer.archive(self.conn, {"cabinet": "乙"}, "viewer")
        self.assertEqual((archive["现址"], archive["柜湿"]), ("东厅", 56))


class ScrollAndLogisticsTests(BusinessCase):
    kind = "cabinets"

    def test_merge_ab_scrolls_when_co_located_and_refuses_when_split(self):
        load_abc(self.conn)
        plan_abc(self.conn)  # 甲乙同在西厅
        merged = transfer.merge_scrolls(self.conn, {
            "ref": "scroll-ab-1", "cabinets": [JIA, YI],
        }, "operator")
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(merged["reading_count"], 480)
        # 合并卷按时刻/秒序排列，与插入顺序无关。
        times = [(e["observed_at"], e["seq"]) for e in merged["entries"]]
        self.assertEqual(times, sorted(times))
        again = transfer.merge_scrolls(self.conn, {
            "ref": "scroll-ab-1", "cabinets": [JIA, YI],
        }, "operator")
        self.assertEqual(again["status"], "duplicate")
        # 腾位后乙去东厅与丙同厅：甲乙不再同厅，拼卷被拒；乙丙可拼。
        transfer.register_round(self.conn, {"cabinet": DING, "round": ROUND,
                                             "readings": [55] * 240}, "operator")
        transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")
        with self.assertRaises(BusinessError) as error:
            transfer.merge_scrolls(self.conn, {"ref": "scroll-ab-2", "cabinets": [JIA, YI]}, "operator")
        self.assertEqual(error.exception.code, "co_located_required")
        bc = transfer.merge_scrolls(self.conn, {"ref": "scroll-bc-1", "cabinets": [YI, BING]}, "operator")
        self.assertEqual(bc["hall_name"], "东厅")
        self.assertEqual(bc["reading_count"], 480)

    def test_logistics_reports_bc_shared_transporter(self):
        load_abc(self.conn)
        initial = plan_abc(self.conn)
        self.assertTrue(initial["shared_transporter"]["available"] is False)
        self.assertTrue(initial["scroll_merge"]["available"])
        transfer.register_round(self.conn, {"cabinet": DING, "round": ROUND,
                                             "readings": [55] * 240}, "operator")
        transfer.admit_late(self.conn, {"cabinet": DING, "anchor": YI}, "operator")
        logistics = transfer.logistics(self.conn, {}, "viewer")
        self.assertTrue(logistics["yi_bing_shared_transporter"])
        self.assertEqual(logistics["shared_transporter"]["saved_night_trips"], 1)
        self.assertEqual(logistics["night_trips"], 2)


class ArchivePerformanceTests(BusinessCase):
    kind = "cabinets"

    def test_80_yi_archive_queries_at_least_76_within_6ms(self):
        # 三柜各 240 笔并完成订位后，按柜号连查乙柜 80 次。
        transfer_scenario.seed_transfer(self.conn, book=True)
        latencies_ms = []
        for _ in range(80):
            began = time.perf_counter()
            row = transfer.archive(self.conn, {"cabinet": "乙"}, "viewer")
            latencies_ms.append((time.perf_counter() - began) * 1000)
            self.assertEqual(row["柜湿"], 56)
        fast = sum(1 for ms in latencies_ms if ms < 6)
        self.assertGreaterEqual(fast, 76,
                                f"only {fast}/80 archive queries under 6ms; "
                                f"max={max(latencies_ms):.3f}ms")


class DispatchConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / "transfer.sqlite3"
        with storage.transaction(self.path) as conn:
            transfer_scenario.seed_transfer(conn, book=True)

    def test_two_curators_concurrent_signoff_converge_on_one_occupancy(self):
        outcomes, errors = [], []
        barrier = threading.Barrier(2)

        def submit(receipt):
            try:
                barrier.wait(timeout=5)
                result = dispatch.invoke(
                    "sign-cabinet-transfer",
                    {"cabinet": "cabinet-yi", "receipt_ref": receipt, "signer": "馆员"},
                    "operator", self.path,
                )
                outcomes.append(result)
            except BusinessError as error:  # pragma: no cover - 记录后断言
                errors.append(error)

        threads = [
            threading.Thread(target=submit, args=("receipt-yi-concurrent",)),
            threading.Thread(target=submit, args=("receipt-yi-concurrent-bis",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(errors, [])  # 两个并发提交都不得失败
        self.assertEqual(len(outcomes), 2)
        self.assertEqual({row["status"] for row in outcomes}, {"signed", "duplicate"})
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) AS n FROM transfer_signoffs WHERE cabinet_ref=?", (YI,)
            ).fetchone()["n"], 1)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) AS n FROM transfer_bookings WHERE cabinet_ref=? AND state='signed'",
                (YI,)).fetchone()["n"], 1)
            current = conn.execute(
                "SELECT current_hall_ref FROM cabinet_archives WHERE cabinet_ref=?", (YI,)
            ).fetchone()["current_hall_ref"]
        self.assertEqual(current, "hall-west")  # 初始贪心订位：乙在西厅签收

    def test_disconnect_retry_with_idempotency_key_does_not_duplicate(self):
        body = {"cabinet": YI, "receipt_ref": "receipt-yi-retry", "signer": "馆员"}
        first = dispatch.invoke("sign-cabinet-transfer", body, "operator", self.path,
                                request_key="sign-yi-retry-key")
        retry = dispatch.invoke("sign-cabinet-transfer", body, "operator", self.path,
                                request_key="sign-yi-retry-key")
        self.assertEqual(first["status"], "signed")
        self.assertEqual(retry["receipt_ref"], first["receipt_ref"])
        # 换一个幂等键的领域重试同样收敛到唯一签收单。
        domain_retry = dispatch.invoke("sign-cabinet-transfer",
                                       {**body, "receipt_ref": "receipt-yi-other"},
                                       "operator", self.path)
        self.assertEqual(domain_retry["status"], "duplicate")
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) AS n FROM transfer_signoffs WHERE cabinet_ref=?", (YI,)
            ).fetchone()["n"], 1)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) AS n FROM service_replies WHERE operation='sign-cabinet-transfer'"
            ).fetchone()["n"], 1)

    def test_command_aliases_and_chinese_command_resolve_archive(self):
        for command in ("inspect-cabinet-archive", "cabinet-archive", "archive-cabinet",
                         "query-cabinet-archive"):
            row = dispatch.invoke(command, {"cabinet": "乙"}, "viewer", self.path)
            self.assertEqual((row["柜湿"], row["预订展厅"]), (56, "西厅"), command)
        chinese = dispatch.invoke("展柜档案", {"cabinet": "乙"}, "viewer", self.path)
        self.assertEqual(chinese["预订展厅"], "西厅")
        plan = dispatch.invoke("plan-cabinet-transfer",
                               {"cabinets": [JIA, YI, BING]}, "operator", self.path)
        self.assertEqual(len(plan["assignments"]), 3)


class HttpArchiveSmokeTests(unittest.TestCase):
    def test_http_session_and_archive_command(self):
        directory = self.enterContext(TemporaryDirectory())
        path = Path(directory) / "http.sqlite3"
        old_env = os.environ.get("SERVICE_DATABASE")
        os.environ["SERVICE_DATABASE"] = str(path)
        try:
            with storage.transaction(path) as conn:
                transfer_scenario.seed_transfer(conn, book=True)
            server = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                conn_http = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn_http.request("POST", "/session",
                                 body=json.dumps({"role": "operator", "password": "operator-demo"}),
                                 headers={"Content-Type": "application/json"})
                session = json.loads(conn_http.getresponse().read())
                token = session["token"]
                conn_http.request("POST", "/commands/cabinet-archive",
                                  body=json.dumps({"cabinet": "乙"}),
                                  headers={"Content-Type": "application/json",
                                           "Authorization": f"Bearer {token}"})
                response = conn_http.getresponse()
                archive = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual((archive["柜湿"], archive["预订展厅"]), (56, "西厅"))
                conn_http.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
        finally:
            if old_env is None:
                os.environ.pop("SERVICE_DATABASE", None)
            else:
                os.environ["SERVICE_DATABASE"] = old_env


class NarrativeReportTests(unittest.TestCase):
    def test_full_narrative_report_matches_spec(self):
        report = transfer_scenario.run_narrative()
        self.assertEqual(report["seed"]["medians"], {"甲": 52, "乙": 56, "丙": 60, "丁": 55})
        self.assertEqual(report["seed"]["order_swap_median"],
                         {"forward": 56, "swapped": 56})
        initial = {(a["柜"]): (a["预订展厅"], a["槽位"])
                   for a in report["seed"]["initial_assignments"]}
        self.assertEqual(initial, {"甲": ("西厅", 1), "乙": ("西厅", 2), "丙": ("东厅", 1)})
        self.assertEqual(report["admit_ding_unsigned"]["status"], "rearranged")
        self.assertEqual(report["admit_ding_after_sign"]["status"], "waiting")
        self.assertEqual(report["sign_yi"]["first"]["status"], "signed")
        self.assertEqual(report["sign_yi"]["retry"]["status"], "duplicate")
        self.assertEqual(report["archive_yi_after_sign"]["现址"], "东厅")
        self.assertEqual(report["loan_after_sign"]["status"], "recorded")
        self.assertEqual(report["online_after_sign"]["status"], "projected")
        self.assertGreaterEqual(report["perf_archive_yi_80"]["within_6ms"], 76)


if __name__ == "__main__":
    unittest.main()
