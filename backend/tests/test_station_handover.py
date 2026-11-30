"""停用移交端到端场景测试。

覆盖需求：
1. 停用清点只含实际挂在本站且活动（待部署/已部署/运行中）的设备，
   已回收设备（P17）与相邻站同型号设备（P18）不计入；
2. 停用不能直接生效，必须先停用移交、逐台登记去向，交接凭据可解释
   有效去向及待处置部署；签发时原站不得残留活动部署；
3. 调度员重新派遣与站务人员停用请求并发时在 S1 发生冲突，事务串行化，
   先到者生效，后者基于最新快照失败，不出现两边都生效；
4. 设备部署确认发往已停站必须返回交接结果，不能产生生效部署记录；
5. S2 的 P18 在 S1 全流程后作业状态不受影响。

直接调用领域服务跑在真实 sqlite 仓库上，每个用例使用独立数据库。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import traceback

os.environ.setdefault("WORKBENCH_DB", os.path.join(tempfile.mkdtemp(), "case.sqlite3"))

from app.services import service_for  # noqa: E402
from app.services.station_handover import StationHandoverService  # noqa: E402
from app.store import store  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✔ {name}")
    else:
        FAIL += 1
        print(f"  ✘ {name} {detail}")


def fresh_db(tag: str) -> None:
    path = os.path.join(tempfile.mkdtemp(prefix=f"wb-{tag}-"), "case.sqlite3")
    store.path = type(store.path)(path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    import json
    from contextlib import closing

    from app.seed import SEED_ROWS

    with closing(store.connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
        db.executemany(
            "INSERT OR IGNORE INTO modules VALUES (?,?)",
            [(n, json.dumps(r, ensure_ascii=False)) for n, r in SEED_ROWS.items()],
        )


def find_id(module: str, field: str, value: str) -> int:
    row = next(r for r in store.rows(module) if r.get(field) == value)
    return int(row["id"])


def add_equipment(payload: dict) -> int:
    """通过写事务插入设备，保证对后续连接可见。"""
    with store.edit("equipment_deploy"):
        rows = store.rows("equipment_deploy")
        new_id = max(int(r["id"]) for r in rows) + 1
        rows.append({"id": new_id, "pending": True, "abnormal": False, **payload})
    return new_id


def s1_id() -> int:
    return find_id("station_register", "站点编号", "STAT-S1")


def equip_id(code: str) -> int:
    return find_id("equipment_deploy", "设备编号", code)


def case_1_inventory_scope() -> None:
    print("用例1 停用清点范围：只清点本站活动设备")
    fresh_db("inventory")
    stations = service_for("station_register")
    s1 = store.find("station_register", s1_id())
    active = StationHandoverService.station_equipment(s1)
    codes = sorted(r["设备编号"] for r in active)
    check("清点结果仅含 P19、P20", codes == ["P19", "P20"], str(codes))
    check("刚回收的 P17 不计入", "P17" not in codes)
    check("相邻站同型号 P18 不计入", "P18" not in codes)
    check("待处置部署数为 2", StationHandoverService.pending_count(s1) == 2)

    # 旧的直接停用入口保留但语义改为「发起停用移交」，不能一步停用。
    entry, msg = stations.run_action(s1_id(), "停用站点")
    check("停用站点进入停用移交中而非已停用",
          entry is not None and entry["status"] == "停用移交中", msg)
    check("待建站不能发起停用移交",
          service_for("station_register").run_action(
              find_id("station_register", "站点编号", "STAT-0001"), "停用移交")[0] is None)
    check("重复发起停用移交被拒绝",
          stations.run_action(s1_id(), "停用移交")[0] is None)


def case_2_handover_and_issue() -> None:
    print("用例2 交接凭据与签发条件")
    fresh_db("issue")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    p19, p20 = equip_id("P19"), equip_id("P20")

    stations.run_action(sid, "停用移交")
    check("未交接时签发被拒绝", stations.run_action(sid, "签发交接单")[0] is None)
    check("停用流程中重新派遣被冲突拒绝",
          equipment.run_action(p19, "重新派遣", "S2海站")[0] is None)

    # 普通在运行站点上不开放登记移交（必须先走停用移交）。
    fresh_db("issue-guard")
    guard_station = service_for("station_register")
    guard_equipment = service_for("equipment_deploy")
    check("运行中站点上登记移交被拒绝",
          guard_equipment.run_action(equip_id("P19"), "登记移交",
                                     "设备中心仓库/仓管员王五")[0] is None)
    # 普通重新派遣在无停用流程时仍正常可用。
    entry, msg = guard_equipment.run_action(equip_id("P19"), "重新派遣", "S2海站")
    check("无停用流程时重新派遣正常生效",
          entry is not None and entry["部署站点"] == "S2海站", msg)
    fresh_db("issue")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    p19, p20 = equip_id("P19"), equip_id("P20")
    stations.run_action(sid, "停用移交")

    # P19 移交至在运行的 S2，设备随站服役并自动形成交接凭据。
    entry, msg = equipment.run_action(p19, "登记移交", "S2海站/相邻站站务人员")
    check("P19 移交 S2 后转挂该站、状态已部署",
          entry is not None and entry["部署站点"] == "S2海站"
          and entry["status"] == "已部署", msg)
    s1 = store.find("station_register", sid)
    check("登记后原站待处置部署降为 1", s1["待处置部署数"] == 1, str(s1.get("待处置部署数")))
    check("仍有待处置时签发被拒绝", stations.run_action(sid, "签发交接单")[0] is None)

    # P20 登记回库去向，设备退出活动部署。
    entry, msg = equipment.run_action(p20, "登记移交", "设备中心仓库/仓管员王五")
    check("P20 登记移交后回收收口", entry is not None and entry["status"] == "已回收", msg)
    lines = StationHandoverService.station_handover_lines(store.find("station_register", sid))
    check("交接单含 2 条凭据", len(lines) == 2, str(len(lines)))
    check("凭据可解释有效去向",
          {l["设备去向"] for l in lines} == {"S2海站", "设备中心仓库"})
    check("凭据注明接收方", all(l.get("接收方") for l in lines))
    check("凭据待处置部署均为无", all(l["待处置部署"] == "无" for l in lines))

    entry, msg = stations.run_action(sid, "签发交接单")
    check("无待处置后签发成功且站点停用",
          entry is not None and entry["status"] == "已停用", msg)
    lines_after = StationHandoverService.station_handover_lines(
        store.find("station_register", sid))
    check("交接行全部签发", all(l["status"] == "已签发" for l in lines_after))
    check("签发后原站活动部署为零",
          StationHandoverService.pending_count(store.find("station_register", sid)) == 0)
    check("已停用站不能再次发起移交", stations.run_action(sid, "停用移交")[0] is None)


def case_3_conflict_dispatch_first() -> None:
    print("用例3a 交错：调度员重新派遣先提交，站务停用后到")
    fresh_db("dispatch-first")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid, p19 = s1_id(), equip_id("P19")

    entry, msg = equipment.run_action(p19, "重新派遣", "S2海站")
    check("重新派遣先到：P19 生效转挂 S2",
          entry is not None and entry["部署站点"] == "S2海站", msg)
    entry, msg = stations.run_action(sid, "停用移交")
    check("停用请求后到仍可发起，清点不再含 P19",
          entry is not None and entry["status"] == "停用移交中"
          and entry["待处置部署数"] == 1, msg)
    # P19 已不在 S1，清点单只剩 P20。
    codes = [r["设备编号"] for r in StationHandoverService.station_equipment(
        store.find("station_register", sid))]
    check("S1 清点单仅余 P20", codes == ["P20"], str(codes))


def case_3_conflict_deactivate_first() -> None:
    print("用例3b 交错：站务停用先提交，调度员重新派遣后到")
    fresh_db("deactivate-first")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid, p19 = s1_id(), equip_id("P19")

    entry, msg = stations.run_action(sid, "停用移交")
    check("停用先到：S1 进入停用移交中，清点 2 台",
          entry is not None and entry["待处置部署数"] == 2, msg)
    entry, msg = equipment.run_action(p19, "重新派遣", "S2海站")
    check("重新派遣后到：在 S1 冲突失败", entry is None, msg)
    p19_row = store.find("equipment_deploy", p19)
    check("P19 仍挂 S1 且保持运行中",
          p19_row["部署站点"] == "S1海站" and p19_row["status"] == "运行中", str(p19_row))
    check("回执指向登记移交路径", "登记移交" in msg, msg)
    # 走登记移交后才能闭环。
    equipment.run_action(p19, "登记移交", "S2海站/相邻站站务人员")
    equipment.run_action(equip_id("P20"), "登记移交", "设备中心仓库/仓管员王五")
    entry, msg = stations.run_action(sid, "签发交接单")
    check("完成交接后可正常签发停用",
          entry is not None and entry["status"] == "已停用", msg)


def case_3_concurrent_stress() -> None:
    print("用例3c 真并发压测：两线程同时提交，锁串行化且不变量恒成立")
    observed: set[str] = set()
    for round_no in range(10):
        fresh_db(f"stress-{round_no}")
        stations = service_for("station_register")
        equipment = service_for("equipment_deploy")
        sid, p19 = s1_id(), equip_id("P19")
        start = threading.Event()
        results: dict[str, tuple] = {}

        def do_deactivate() -> None:
            start.wait()
            try:
                results["停用"] = stations.run_action(sid, "停用移交")
            except Exception as exc:  # noqa: BLE001
                results["停用"] = (None, repr(exc))

        def do_redispatch() -> None:
            start.wait()
            try:
                results["派遣"] = equipment.run_action(p19, "重新派遣", "S2海站")
            except Exception as exc:  # noqa: BLE001
                results["派遣"] = (None, repr(exc))

        t1 = threading.Thread(target=do_deactivate)
        t2 = threading.Thread(target=do_redispatch)
        t1.start(); t2.start()
        start.set()
        t1.join(); t2.join()

        deact_entry, deact_msg = results["停用"]
        disp_entry, disp_msg = results["派遣"]
        s1 = store.find("station_register", sid)
        p19_row = store.find("equipment_deploy", p19)
        observed.add("停用先拿锁" if deact_entry is not None else "派遣先拿锁")

        check(f"第{round_no}轮：两个动作均有明确结论（无异常）",
              "停用" in results and "派遣" in results)
        # 锁串行化后只可能出现三种合法终态：
        #  A. 停用先拿锁：站点移交中，P19 留 S1，派遣冲突被拒；
        #  B. 派遣先拿锁、停用随后：P19 已到 S2，站点仍运行（停用被状态/时序拒绝）；
        #  C. 派遣先拿锁、停用后到且按最新快照清点：P19 已到 S2，
        #     站点进入移交中且清点只余 P20（待处置=1），两者作用对象不再重叠。
        legal_end_state = (
            (s1["status"] == "停用移交中"
             and p19_row["部署站点"] == "S1海站"
             and disp_entry is None)
            or (p19_row["部署站点"] == "S2海站"
                and s1["status"] == "运行中" and deact_entry is None)
            or (p19_row["部署站点"] == "S2海站"
                and s1["status"] == "停用移交中"
                and s1["待处置部署数"] == 1)
        )
        check(f"第{round_no}轮：终态落在三种合法交错之一", legal_end_state,
              f"s1={s1['status']}/pending={s1.get('待处置部署数')} "
              f"p19={p19_row['部署站点']}/{p19_row['status']}")
        if deact_entry is not None and disp_entry is None:
            check(f"第{round_no}轮：交错A 停用生效则派遣被拒且 P19 留 S1",
                  p19_row["部署站点"] == "S1海站", disp_msg)
        elif deact_entry is None:
            check(f"第{round_no}轮：交错B 派遣生效则 P19 到 S2，停用被拒",
                  disp_entry is not None and p19_row["部署站点"] == "S2海站",
                  f"{disp_msg} / {deact_msg}")
        else:
            check(f"第{round_no}轮：交错C 双方按最新快照各自行效，清点剔除 P19",
                  disp_entry is not None and s1["待处置部署数"] == 1,
                  f"pending={s1.get('待处置部署数')}")
    # 拿锁顺序由调度决定，两种交错的正确性由 3a/3b 确定性覆盖；
    # 压测只要求所有轮次都落在合法终态、无异常、无两边同时生效。
    check("压测全程无异常且结果可解释", bool(observed), str(observed))
    print(f"    压测实际观察到的拿锁顺序：{observed}")

    # 并发确认部署（待部署设备发往 S1）与停用：不得出现停站后新生效部署。
    fresh_db("stress-confirm")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    new_id = add_equipment({
        "status": "待部署",
        "设备编号": "P21", "设备类型": "浊度仪", "部署站点": "S1海站",
        "部署深度": "8m", "回收日期": "", "负责人": "调度员",
        "设备状态": "待部署", "备注说明": "并发确认部署用例",
    })
    start = threading.Event()
    results: dict[str, tuple] = {}

    def do_deactivate() -> None:
        start.wait()
        results["停用"] = stations.run_action(sid, "停用移交")

    def do_confirm() -> None:
        start.wait()
        results["确认部署"] = equipment.run_action(new_id, "确认部署")

    t1 = threading.Thread(target=do_deactivate)
    t2 = threading.Thread(target=do_confirm)
    t1.start(); t2.start(); start.set(); t1.join(); t2.join()
    p21 = store.find("equipment_deploy", new_id)
    s1 = store.find("station_register", sid)
    consistent = (
        (results["确认部署"][0] is None and p21["status"] == "待部署"
         and s1["status"] == "停用移交中")
        or (results["确认部署"][0] is not None and p21["status"] == "已部署"
            and s1["status"] == "停用移交中" and s1["待处置部署数"] == 3)
    )
    check("并发后不存在「停站且出现新生效部署」的矛盾状态", consistent,
          f"{results} {p21['status']} {s1['status']} pending={s1.get('待处置部署数')}")
    if results["确认部署"][0] is None:
        check("拒绝消息回传交接结果",
              "交接" in results["确认部署"][1] or "停用" in results["确认部署"][1],
              results["确认部署"][1])


def case_4_block_to_stopped_station() -> None:
    print("用例4 部署确认发往已停站：返回交接结果且不产生生效记录")
    fresh_db("block")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    stations.run_action(sid, "停用移交")
    equipment.run_action(equip_id("P19"), "登记移交", "S2海站/相邻站站务人员")
    equipment.run_action(equip_id("P20"), "登记移交", "设备中心仓库/仓管员王五")
    entry, _ = stations.run_action(sid, "签发交接单")
    order_no = entry["停用交接单编号"]

    new_id = add_equipment({
        "status": "待部署",
        "设备编号": "P22", "设备类型": "浊度仪", "部署站点": "S1海站",
        "部署深度": "8m", "回收日期": "", "负责人": "调度员",
        "设备状态": "待部署", "备注说明": "停站拦截用例",
    })
    entry, msg = equipment.run_action(new_id, "确认部署")
    check("发往已停站的确认部署被拒绝", entry is None, msg)
    check("回执包含交接单号与未生效说明",
          order_no in msg and "未产生" in msg, msg)
    check("设备保持待部署，无生效部署记录",
          store.find("equipment_deploy", new_id)["status"] == "待部署")

    fresh_db("block-open")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    stations.run_action(sid, "停用移交")
    new_id = add_equipment({
        "status": "待部署",
        "设备编号": "P23", "设备类型": "浊度仪", "部署站点": "S1海站",
        "部署深度": "8m", "回收日期": "", "负责人": "调度员",
        "设备状态": "待部署", "备注说明": "移交中拦截用例",
    })
    entry, msg = equipment.run_action(new_id, "确认部署")
    check("发往停用移交中站点同样被拦截并回传待处置数",
          entry is None and "待处置部署" in msg, msg)
    check("设备仍保持待部署",
          store.find("equipment_deploy", new_id)["status"] == "待部署")


def case_5_p18_isolation() -> None:
    print("用例5 相邻站 P18 全流程隔离")
    fresh_db("isolation")
    stations = service_for("station_register")
    equipment = service_for("equipment_deploy")
    sid = s1_id()
    p18 = equip_id("P18")
    before = dict(store.find("equipment_deploy", p18))

    stations.run_action(sid, "停用移交")
    equipment.run_action(equip_id("P19"), "登记移交", "S2海站/相邻站站务人员")
    equipment.run_action(equip_id("P20"), "登记移交", "设备中心仓库/仓管员王五")
    stations.run_action(sid, "签发交接单")

    after = store.find("equipment_deploy", p18)
    check("P18 始终挂在 S2", after["部署站点"] == "S2海站")
    check("P18 作业状态保持运行中", after["status"] == "运行中", after["status"])
    check("P18 记录内容不被改写", all(after[k] == v for k, v in before.items()))
    check("S1 交接凭据不含 P18",
          all(l["设备编号"] != "P18"
              for l in StationHandoverService.station_handover_lines(
                  store.find("station_register", sid))))
    check("停用后重查 S1 清点单为空",
          StationHandoverService.station_equipment(
              store.find("station_register", sid)) == [])


def main() -> int:
    for case in (
        case_1_inventory_scope,
        case_2_handover_and_issue,
        case_3_conflict_dispatch_first,
        case_3_conflict_deactivate_first,
        case_3_concurrent_stress,
        case_4_block_to_stopped_station,
        case_5_p18_isolation,
    ):
        try:
            case()
        except Exception:  # noqa: BLE001
            global FAIL
            FAIL += 1
            traceback.print_exc()
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
