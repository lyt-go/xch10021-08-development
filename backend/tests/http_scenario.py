"""HTTP 级端到端验证：经真实 FastAPI 路由跑停用移交全链路。"""
from __future__ import annotations

import concurrent.futures
import json
import os
import urllib.parse
import urllib.request

BASE = os.environ.get("SCENARIO_API", "http://127.0.0.1:8011/api")


def call(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        return {"ok": False, "http_status": exc.code, "message": exc.read().decode()}


def find(module: str, field: str, value: str) -> dict:
    rows = call("GET", f"/{module}?size=200")["items"]
    return next(r for r in rows if r.get(field) == value)


def action(module: str, entry_id: int, name: str, remark: str | None = None) -> dict:
    body = {"action": name}
    if remark is not None:
        body["remark"] = remark
    return call("POST", f"/{module}/{entry_id}/actions", body)


s1 = find("station_register", "站点编号", "STAT-S1")
s2 = find("station_register", "站点编号", "STAT-S2")
p17 = find("equipment_deploy", "设备编号", "P17")
p18 = find("equipment_deploy", "设备编号", "P18")
p19 = find("equipment_deploy", "设备编号", "P19")
p20 = find("equipment_deploy", "设备编号", "P20")
print("初始：S1=", s1["status"], " P17=", p17["status"], " P18=", p18["status"],
      " P19=", p19["status"], " P20=", p20["status"])

# 1. 发起停用移交，回执应说明清点范围（不含 P17/P18）。
r = action("station_register", s1["id"], "停用移交")
print("\n[停用移交]", r["ok"], "|", r["message"])
assert r["ok"] and r["entry"]["status"] == "停用移交中"
assert r["entry"]["待处置部署数"] == 2
assert "P19" in r["message"] and "P20" in r["message"]
assert "P17" not in r["message"] and "P18" not in r["message"]

# 2. 并发：重新派遣 P19 与（重复）停用请求，验证串行化。
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
    futs = [
        pool.submit(action, "equipment_deploy", p19["id"], "重新派遣", "S2海站"),
        pool.submit(action, "station_register", s1["id"], "停用移交"),
    ]
    rd, deact = [f.result() for f in futs]
print("\n[并发-重新派遣]", rd["ok"], "|", rd["message"])
print("[并发-重复停用]", deact["ok"], "|", deact["message"])
assert rd["ok"] is False and "冲突" in rd["message"]
assert deact["ok"] is False

# 3. 待部署设备发往移交中的 S1：必须拦截并回传交接结果。
created = call("POST", "/equipment_deploy", {"values": {
    "设备编号": "P21", "设备类型": "浊度仪", "部署站点": "S1海站",
    "部署深度": "8m", "负责人": "调度员", "设备状态": "待部署"}})
p21 = created["entry"]
block = action("equipment_deploy", p21["id"], "确认部署")
print("\n[发往移交中站点]", block["ok"], "|", block["message"])
assert block["ok"] is False and "待处置部署" in block["message"]
assert find("equipment_deploy", "设备编号", "P21")["status"] == "待部署"

# 4. 未完成交接时签发被拒。
reject = action("station_register", s1["id"], "签发交接单")
print("\n[提前签发]", reject["ok"], "|", reject["message"])
assert reject["ok"] is False

# 5. 逐台登记去向：P19 移交 S2，P20 回库；
#    被拦截的 P21 仍挂在 S1（待部署），同样属于待处置部署，需登记去向。
h1 = action("equipment_deploy", p19["id"], "登记移交", "S2海站/相邻站站务人员")
h2 = action("equipment_deploy", p20["id"], "登记移交", "设备中心仓库/仓管员王五")
h3 = action("equipment_deploy", p21["id"], "登记移交", "设备中心仓库/调度暂存")
print("\n[P19 登记移交]", h1["ok"], "|", h1["message"])
print("[P20 登记移交]", h2["ok"], "|", h2["message"])
print("[P21 登记移交]", h3["ok"], "|", h3["message"])
assert h1["ok"] and h2["ok"] and h3["ok"]

# 6. 交接单凭据可解释去向与待处置。
handover = call("GET", "/station_handover?size=200")["items"]
print("\n[交接凭据]")
for line in handover:
    print("  ", {k: line[k] for k in
          ("交接单编号", "设备编号", "设备去向", "接收方", "待处置部署", "status")})
assert {l["设备去向"] for l in handover} == {"S2海站", "设备中心仓库"}
assert all(l["待处置部署"] == "无" for l in handover)
assert len(handover) == 3

# 7. 签发，站点停用。
issued = action("station_register", s1["id"], "签发交接单")
print("\n[签发交接单]", issued["ok"], "|", issued["message"])
assert issued["ok"] and issued["entry"]["status"] == "已停用"

# 8. 已停站部署确认：返回交接结果，不产生生效记录。
created2 = call("POST", "/equipment_deploy", {"values": {
    "设备编号": "P22", "设备类型": "波浪浮标", "部署站点": "S1海站",
    "部署深度": "6m", "负责人": "调度员", "设备状态": "待部署"}})
p22 = created2["entry"]
block2 = action("equipment_deploy", p22["id"], "确认部署")
print("\n[发往已停站]", block2["ok"], "|", block2["message"])
assert block2["ok"] is False and "HO-" in block2["message"] and "未产生" in block2["message"]
assert find("equipment_deploy", "设备编号", "P22")["status"] == "待部署"

# 9. P18 全程不受影响。
p18_after = find("equipment_deploy", "设备编号", "P18")
print("\n[P18 复核]", p18_after["部署站点"], p18_after["status"])
assert p18_after["部署站点"] == "S2海站" and p18_after["status"] == "运行中"

# 10. 列表过滤与导出仍可用。
query = urllib.parse.urlencode({"部署站点": "S2海站", "size": 200})
filtered = call("GET", f"/equipment_deploy?{query}")["items"]
export_req = urllib.request.Request(BASE + "/station_handover/export")
with urllib.request.urlopen(export_req) as resp:
    csv_text = resp.read().decode()
print("\n[S2 过滤结果]", sorted(r["设备编号"] for r in filtered))
print("[交接单导出首行]", csv_text.splitlines()[0])
assert "P18" in [r["设备编号"] for r in filtered]
assert csv_text.startswith("﻿\"id\"") or "交接单编号" in csv_text

print("\n全部 HTTP 场景断言通过")
