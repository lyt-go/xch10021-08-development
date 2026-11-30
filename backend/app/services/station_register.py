"""站点登记领域服务。

停用流程改造：站点不可直接停用，必须先发起「停用移交」，清点实际挂在本站
仍在运行/部署中的设备并逐条登记去向；交接单签发时原站不得残留尚未移交的
活动部署，签发后站点才置为「已停用」。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.station_handover import (
    ACTIVE_EQUIPMENT_STATUSES,
    EQUIPMENT_MODULE,
    HANDOVER_MODULE,
    StationHandoverService,
)
from app.store import store

# 站点正向状态机：前向动作的合法源状态。
STATION_ACTION_SOURCES = {
    "确认建站": {"待建站"},
    "启用站点": {"已建站"},
    "停用移交": {"运行中"},
    "停用站点": {"运行中"},          # 旧入口保留为别名，语义同停用移交
    "签发交接单": {"停用移交中"},
}

TRANSACTION_MODULES = ("station_register", HANDOVER_MODULE, EQUIPMENT_MODULE)


class StationRegisterService(BaseModuleService):
    MODULE = "station_register"
    ENTITY = "监测站点"
    OPERATION_TERM = "确认建站"
    ACTION_HOLD = None
    LIST_FIELDS = ["站点编号", "站点名称", "所属海域", "经纬坐标", "站点类型", "建站日期", "登记人", "备注说明"]
    REQUIRED_FIELDS = ["站点编号", "站点名称", "所属海域"]
    STATUS_ORDER = ["待建站", "已建站", "运行中", "停用移交中", "已停用"]
    ACTION_RULES = {
        "确认建站": "已建站",
        "启用站点": "运行中",
        "停用移交": "停用移交中",
        "停用站点": "停用移交中",
        "签发交接单": "已停用",
    }
    NEGATIVE_ACTIONS = ["停用移交", "停用站点"]

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        # 停用移交涉及站点、交接单、设备三类记录的联动写入，统一走跨模块事务；
        # BEGIN IMMEDIATE 使并发的重新派遣/停用请求串行化，避免 S1 式冲突。
        if action in ("停用移交", "停用站点", "签发交接单"):
            with store.edit_many(TRANSACTION_MODULES):
                return self._deactivation_flow(entry_id, action, remark)
        with store.edit(self.MODULE):
            return self._run_action(entry_id, action, remark)

    def _run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        allowed = STATION_ACTION_SOURCES.get(action)
        if allowed is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") not in allowed:
            return None, (
                f"站点当前状态为「{entry.get('status')}」，"
                f"不能执行{action}（允许状态：{'、'.join(sorted(allowed))}）"
            )
        return super()._run_action(entry_id, action, remark)

    # ---- 停用移交流程 ------------------------------------------------

    def _deactivation_flow(
        self, entry_id: int, action: str, remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        station = store.find(self.MODULE, entry_id)
        if station is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        if action in ("停用移交", "停用站点"):
            return self._request_handover(station, remark)
        if action == "签发交接单":
            return self._issue_handover(station)
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def _request_handover(
        self, station: dict[str, Any], remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        current = station.get("status")
        if current == "停用移交中":
            return None, "站点已在停用移交流程中，请先完成设备交接并签发交接单"
        if current == "已停用":
            issued = StationHandoverService.issued_order(station)
            order_no = issued.get("交接单编号") if issued else "—"
            return None, (
                f"站点已停用，停用交接单{order_no}已签发，设备去向以交接凭据为准，"
                "不能重复发起停用移交"
            )
        if current != "运行中":
            return None, f"站点当前状态为「{current}」，仅运行中的站点可发起停用移交"

        handover_rows = store.rows(HANDOVER_MODULE)
        order_no = self._new_order_no(handover_rows)
        # 只清点实际挂在本站且仍处于活动部署的设备：
        # 已回收设备、相邻站同型号设备均不在清单内。
        active_equipment = StationHandoverService.station_equipment(station)

        station["status"] = "停用移交中"
        station["pending"] = True
        station["abnormal"] = True
        station["停用交接单编号"] = order_no
        station["待处置部署数"] = len(active_equipment)

        detail = "、".join(
            f"{item.get('设备编号')}（{item.get('status')}）"
            for item in active_equipment
        ) or "无活动设备"
        message = (
            f"已发起停用移交，交接单{order_no}待处理；"
            f"本站活动部署清点 {len(active_equipment)} 台（已回收设备、相邻站同型号设备不计入）：{detail}。"
            "请逐条登记设备去向并在无待处置部署后签发交接单。"
        )
        return station, message

    def _issue_handover(
        self, station: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if station.get("status") != "停用移交中":
            return None, (
                f"站点当前状态为「{station.get('status')}」，"
                "未进入停用移交流程，不能签发交接单"
            )

        handover_rows = store.rows(HANDOVER_MODULE)
        lines = StationHandoverService.station_handover_lines(station, handover_rows)
        open_lines = [line for line in lines if line.get("status") != "已签发"]
        pending = StationHandoverService.pending_count(station)

        # 签发硬条件：原站不得有尚未移交的活动部署。
        if pending > 0 or not open_lines:
            leftovers = "、".join(
                f"{item.get('设备编号')}（{item.get('status')}）"
                for item in StationHandoverService.station_equipment(station)
            ) or "无"
            reason = (
                "尚未登记任何设备交接凭据"
                if not open_lines
                else f"仍有 {pending} 台活动部署未移交：{leftovers}"
            )
            return None, f"交接单签发被拒绝：{reason}"

        order_no = open_lines[0].get("交接单编号")
        for line in open_lines:
            line["status"] = "已签发"
            line["pending"] = False
            line["待处置部署"] = "无"

        station["status"] = "已停用"
        station["pending"] = False
        station["abnormal"] = True
        station["停用交接单编号"] = order_no
        station["待处置部署数"] = 0

        destinations = sorted({
            str(line.get("设备去向")) for line in open_lines if line.get("设备去向")
        })
        message = (
            f"停用交接单{order_no}已签发，站点正式停用；"
            f"共交接 {len(open_lines)} 台设备，有效去向：{'、'.join(destinations)}；"
            "待处置部署：无。"
        )
        return station, message

    @staticmethod
    def _new_order_no(handover_rows: list[dict[str, Any]]) -> str:
        sequence = (
            int(str(row.get("交接单编号", "")).removeprefix("HO-"))
            for row in handover_rows
            if str(row.get("交接单编号", "")).removeprefix("HO-").isdigit()
        )
        return f"HO-{max(sequence, default=0) + 1:04d}"
