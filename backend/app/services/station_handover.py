"""停用移交领域服务。

停用站点不能直接置为「已停用」，必须先发起停用移交并逐条登记本站仍在
运行/部署中的设备去向；交接单签发时原站不得残留尚未移交的活动部署。
本服务的写动作由站点登记/设备部署的跨模块事务驱动，自身只提供快照与
交接行的构造、校验和状态流转。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 仍挂在站点、构成活动部署的设备状态；已回收设备不计入清点与待处置。
ACTIVE_EQUIPMENT_STATUSES = ("待部署", "已部署", "运行中")
HANDOVER_MODULE = "station_handover"
STATION_MODULE = "station_register"
EQUIPMENT_MODULE = "equipment_deploy"


class StationHandoverService(BaseModuleService):
    MODULE = HANDOVER_MODULE
    ENTITY = "停用交接单"
    OPERATION_TERM = "登记交接"
    LIST_FIELDS = [
        "交接单编号", "原站点编号", "原站点名称", "设备编号", "设备类型",
        "设备去向", "接收方", "待处置部署", "交接日期", "经办人", "备注说明",
    ]
    REQUIRED_FIELDS = ["交接单编号", "原站点编号", "原站点名称", "设备编号"]
    STATUS_ORDER = ["待交接", "已交接", "已签发"]
    ACTION_RULES = {"登记交接": "已交接", "签发交接单": "已签发"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 交接凭据只能由停用移交/登记移交流程生成，禁止通用登记入口直接造单。
        raise PermissionError("停用交接单由停用移交流程自动生成，不能手工登记")

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        # 交接行状态由站点签发/设备登记流程联动写入，禁止单条直接改状态，
        # 避免绕过「签发时原站不得残留活动部署」的硬条件。
        return None, (
            "停用交接单不支持单条操作：请在设备部署模块用「登记移交」登记去向，"
            "并在站点登记模块用「签发交接单」统一签发"
        )

    # ---- 跨模块查询 -------------------------------------------------

    @staticmethod
    def station_identities(station: dict[str, Any]) -> set[str]:
        return {
            str(station.get("站点编号") or "").strip(),
            str(station.get("站点名称") or "").strip(),
        } - {""}

    @classmethod
    def station_equipment(cls, station: dict[str, Any]) -> list[dict[str, Any]]:
        """实际挂在本站的设备：按站点编号或名称匹配。

        仅返回活动部署（待部署/已部署/运行中）；已回收设备与相邻站同型号
        设备因部署站点不同，天然不会落入结果。
        """
        identities = cls.station_identities(station)
        return [
            row for row in store.rows(EQUIPMENT_MODULE)
            if str(row.get("部署站点") or "").strip() in identities
            and row.get("status") in ACTIVE_EQUIPMENT_STATUSES
        ]

    @classmethod
    def station_handover_lines(
        cls, station: dict[str, Any], snapshot: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        identities = cls.station_identities(station)
        rows = snapshot if snapshot is not None else store.rows(HANDOVER_MODULE)
        return [
            row for row in rows
            if str(row.get("原站点编号") or "").strip() in identities
            or str(row.get("原站点名称") or "").strip() in identities
        ]

    @classmethod
    def pending_count(cls, station: dict[str, Any]) -> int:
        """待处置部署数：本站活动设备中尚无「已交接」凭据的数量。"""
        handed = {
            str(row.get("设备编号"))
            for row in cls.station_handover_lines(station)
            if row.get("status") in ("已交接", "已签发")
        }
        return sum(
            1 for row in cls.station_equipment(station)
            if str(row.get("设备编号")) not in handed
        )

    @classmethod
    def open_order(
        cls, station: dict[str, Any], snapshot: list[dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        """本站进行中的交接单（任一交接行尚未签发即视为未闭环）。

        停用移交发起时尚无交接行，仅凭站点上的交接单编号也能定位到在途单据。
        """
        lines = cls.station_handover_lines(station, snapshot)
        line = next((row for row in lines if row.get("status") != "已签发"), None)
        if line is not None:
            return line
        if station.get("status") == "停用移交中" and station.get("停用交接单编号"):
            return {"交接单编号": station["停用交接单编号"]}
        return None

    @classmethod
    def issued_order(cls, station: dict[str, Any]) -> dict[str, Any] | None:
        lines = cls.station_handover_lines(station)
        return next((row for row in lines if row.get("status") == "已签发"), None)

    # ---- 交接行构造（运行在调用方的跨模块事务内） -------------------

    @staticmethod
    def next_id(rows: list[dict[str, Any]]) -> int:
        return max((int(row.get("id", 0)) for row in rows), default=0) + 1

    @classmethod
    def build_line(
        cls,
        station: dict[str, Any],
        equipment: dict[str, Any],
        order_no: str,
        destination: str,
        receiver: str,
        operator: str,
        remark: str,
    ) -> dict[str, Any]:
        from datetime import date

        return {
            "id": cls.next_id(store.rows(HANDOVER_MODULE)),
            "status": "已交接",
            "pending": False,
            "abnormal": False,
            "交接单编号": order_no,
            "原站点编号": station.get("站点编号", ""),
            "原站点名称": station.get("站点名称", ""),
            "设备编号": equipment.get("设备编号", ""),
            "设备类型": equipment.get("设备类型", ""),
            "设备去向": destination,
            "接收方": receiver,
            "待处置部署": "无",
            "交接日期": equipment.get("回收日期") or date.today().isoformat(),
            "经办人": operator,
            "备注说明": remark,
        }

    @staticmethod
    def parse_destination(remark: str) -> tuple[str, str]:
        """解析「移交至 S2海站/接收人 张三」形式的交接备注。"""
        text = (remark or "").strip()
        if not text:
            return "设备仓库", "仓库管理员"
        body = text
        for prefix in ("移交至", "移交到", "调往"):
            if body.startswith(prefix):
                body = body[len(prefix):].strip()
                break
        if "/" in body:
            destination, receiver = (part.strip() for part in body.split("/", 1))
            return destination or "设备仓库", receiver or "仓库管理员"
        return body, "设备仓库"

    @classmethod
    def refresh_pending(
        cls, station: dict[str, Any], snapshot: list[dict[str, Any]]
    ) -> None:
        """按最新设备清点结果刷新交接行上的待处置部署标记。"""
        pending_equipment = {
            str(row.get("设备编号")) for row in cls.station_equipment(station)
        }
        for line in cls.station_handover_lines(station, snapshot):
            if line.get("status") == "已签发":
                line["待处置部署"] = "无"
            elif str(line.get("设备编号")) in pending_equipment:
                line["待处置部署"] = "待处置"
            else:
                line["待处置部署"] = "无"
