"""HTTP 真并发：同一 S1 上同时发起停用与 P19 重新派遣，多轮验证。"""
from __future__ import annotations

import concurrent.futures
import json
import os
import urllib.parse
import urllib.request

BASE = os.environ.get("SCENARIO_API", "http://127.0.0.1:8016/api")


def call(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        return {"ok": False, "http_status": exc.code, "message": exc.read().decode()}


def find(module: str, field: str, value: str) -> dict:
    q = urllib.parse.urlencode({field: value, "size": 200})
    return next(r for r in call("GET", f"/{module}?{q}")["items"])


for round_no in range(6):
    # 每轮用独立的 S1 副本，避免状态累积：新建站点与设备。
    station = call("POST", "/station_register", {"values": {
        "站点编号": f"STAT-C{round_no}", "站点名称": f"C{round_no}海站",
        "所属海域": "并发海域"}})["entry"]
    call("POST", f"/station_register/{station['id']}/actions", {"action": "确认建站"})
    call("POST", f"/station_register/{station['id']}/actions", {"action": "启用站点"})
    equip = call("POST", "/equipment_deploy", {"values": {
        "设备编号": f"PC{round_no}", "设备类型": "剖面仪",
        "部署站点": f"C{round_no}海站"}})["entry"]
    call("POST", f"/equipment_deploy/{equip['id']}/actions", {"action": "确认部署"})
    call("POST", f"/equipment_deploy/{equip['id']}/actions", {"action": "标记运行"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [
            pool.submit(call, "POST",
                        f"/station_register/{station['id']}/actions",
                        {"action": "停用移交"}),
            pool.submit(call, "POST",
                        f"/equipment_deploy/{equip['id']}/actions",
                        {"action": "重新派遣", "remark": "S2海站"}),
        ]
        deact, dispatch = futs[0].result(), futs[1].result()

    final_station = find("station_register", "站点编号", f"STAT-C{round_no}")
    final_equip = find("equipment_deploy", "设备编号", f"PC{round_no}")
    assert "http_status" not in deact and "http_status" not in dispatch, (deact, dispatch)
    legal = (
        (final_station["status"] == "停用移交中"
         and final_equip["部署站点"] == f"C{round_no}海站"
         and dispatch["ok"] is False)
        or (final_equip["部署站点"] == "S2海站"
            and final_station["status"] == "运行中" and deact["ok"] is False)
        or (final_equip["部署站点"] == "S2海站"
            and final_station["status"] == "停用移交中")
    )
    print(f"轮次{round_no}: 停用ok={deact['ok']} 派遣ok={dispatch['ok']} "
          f"站={final_station['status']} 设备站点={final_equip['部署站点']} 合法={legal}")
    assert legal, (deact, dispatch, final_station, final_equip)

print("\nHTTP 并发 6 轮全部落在合法终态，无 5xx、无矛盾状态")
