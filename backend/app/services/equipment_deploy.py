"""设备部署领域服务。

与停用移交联动的规则：
- 「确认部署」发往已停用（含停用移交中）站点时必须返回交接结果，
  不能产生生效的部署记录；
- 「重新派遣」把活动设备调往其他在运行站点，目标站须处于运行中；
  原站一旦进入停用移交，重新派遣即与停用请求冲突并被拒绝，
  设备去向改由「登记移交」逐条写入停用交接单；
- 并发的重新派遣与停用请求在跨模块写事务中串行化，先到者生效，
  后者基于最新快照判定冲突并失败。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.station_handover import (
    ACTIVE_EQUIPMENT_STATUSES,
    HANDOVER_MODULE,
    STATION_MODULE,
    StationHandoverService,
)
from app.store import store

EQUIPMENT_ACTION_SOURCES = {
    "确认部署": {"待部署"},
    "标记运行": {"已部署"},
    "回收设备": {"已部署", "运行中"},
    "重新派遣": set(ACTIVE_EQUIPMENT_STATUSES),
    # 停用移交期间逐条登记设备去向（回库、处置或移交其他站点）。
    "登记移交": set(ACTIVE_EQUIPMENT_STATUSES),
}

TRANSACTION_MODULES = ("station_register", HANDOVER_MODULE, "equipment_deploy")


class EquipmentDeployService(BaseModuleService):
    MODULE = "equipment_deploy"
    ENTITY = "设备记录"
    OPERATION_TERM = "确认部署"
    ACTION_HOLD = None
    LIST_FIELDS = ["设备编号", "设备类型", "部署站点", "部署深度", "回收日期", "负责人", "设备状态", "备注说明"]
    REQUIRED_FIELDS = ["设备编号", "设备类型", "部署站点"]
    STATUS_ORDER = ["待部署", "已部署", "运行中", "已回收"]
    ACTION_RULES = {
        "确认部署": "已部署",
        "标记运行": "运行中",
        "回收设备": "已回收",
        "重新派遣": "已部署",
        "登记移交": "已回收",
    }
    NEGATIVE_ACTIONS = []

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        if action in ("确认部署", "重新派遣", "登记移交"):
            with store.edit_many(TRANSACTION_MODULES):
                return self._dispatch_flow(entry_id, action, remark)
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
        allowed = EQUIPMENT_ACTION_SOURCES.get(action)
        if allowed is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") not in allowed:
            return None, (
                f"设备当前状态为「{entry.get('status')}」，"
                f"不能执行{action}（允许状态：{'、'.join(sorted(allowed))}）"
            )
        return super()._run_action(entry_id, action, remark)

    # ---- 派遣类流程 --------------------------------------------------

    def _dispatch_flow(
        self, entry_id: int, action: str, remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        equipment = store.find(self.MODULE, entry_id)
        if equipment is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        allowed = EQUIPMENT_ACTION_SOURCES.get(action)
        if allowed is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if equipment.get("status") not in allowed:
            return None, (
                f"设备当前状态为「{equipment.get('status')}」，"
                f"不能执行{action}（允许状态：{'、'.join(sorted(allowed))}）"
            )

        if action == "确认部署":
            return self._confirm_deploy(equipment)
        if action == "登记移交":
            return self._register_handover(equipment, remark)
        return self._redispatch(equipment, remark)

    def _find_station(self, name_or_code: str) -> dict[str, Any] | None:
        target = (name_or_code or "").strip()
        if not target:
            return None
        for station in store.rows(STATION_MODULE):
            if target in StationHandoverService.station_identities(station):
                return station
        return None

    @staticmethod
    def _station_block_message(station: dict[str, Any]) -> str:
        """构造发往停用流程中/已停用站点时的交接结果说明。"""
        issued = StationHandoverService.issued_order(station)
        if issued:
            return (
                f"目标站点「{station.get('站点名称')}」已停用，"
                f"停用交接单{issued.get('交接单编号')}已签发，"
                f"设备有效去向以交接凭据为准（示例去向：{issued.get('设备去向')}），"
                "部署未生效，未产生新的部署记录。"
            )
        open_order = StationHandoverService.open_order(station)
        order_no = open_order.get("交接单编号") if open_order else station.get("停用交接单编号", "—")
        pending = StationHandoverService.pending_count(station)
        return (
            f"目标站点「{station.get('站点名称')}」处于停用移交流程（交接单{order_no}），"
            f"尚有 {pending} 台待处置部署，设备不得再发往该站；"
            "本次部署被拒绝并返回交接结果，未产生生效的部署记录。"
        )

    def _confirm_deploy(
        self, equipment: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        station = self._find_station(str(equipment.get("部署站点") or ""))
        if station is not None and station.get("status") in ("停用移交中", "已停用"):
            # 硬性拦截：设备状态保持「待部署」，不产生生效部署记录，
            # 响应中带回可解释有效去向与待处置部署的交接结果。
            return None, self._station_block_message(station)
        return super()._run_action(int(equipment["id"]), "确认部署")

    def _redispatch(
        self, equipment: dict[str, Any], remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        target_name = (remark or "").strip()
        if not target_name:
            return None, "重新派遣必须在备注中注明目标站点（站点编号或站点名称）"
        target = self._find_station(target_name)
        if target is None:
            return None, f"目标站点「{target_name}」未登记，无法重新派遣"
        if target.get("status") != "运行中":
            return None, (
                f"目标站点「{target.get('站点名称')}」当前状态为「{target.get('status')}」，"
                "仅运行中的站点可接收重新派遣设备"
            )

        origin_name = str(equipment.get("部署站点") or "").strip()
        origin = self._find_station(origin_name)
        if origin is not None and target["id"] == origin["id"]:
            return None, "目标站点与设备当前所在站点相同，无需重新派遣"
        if origin is not None and origin.get("status") == "停用移交中":
            # 并发冲突的收口点：原站已进入停用移交，调度派遣与停用请求在 S1
            # 发生冲突，重新派遣必须失败，设备去向只能走「登记移交」凭据。
            order_no = origin.get("停用交接单编号", "—")
            return None, (
                f"原站点「{origin.get('站点名称')}」处于停用移交流程"
                f"（交接单{order_no}），重新派遣与停用请求冲突，"
                "请改用「登记移交」登记设备去向，不能直接重新派遣"
            )
        if origin is not None and origin.get("status") == "已停用":
            issued = StationHandoverService.issued_order(origin)
            order_no = issued.get("交接单编号") if issued else "—"
            return None, (
                f"原站点「{origin.get('站点名称')}」已停用（交接单{order_no}），"
                "设备去向已由交接凭据固定，不能再发起重新派遣"
            )

        # 执行派遣：设备挂到目标站并回到「已部署」，等待重新标记运行。
        equipment["部署站点"] = target.get("站点名称") or origin_name
        equipment["status"] = "已部署"
        equipment["pending"] = True
        equipment["abnormal"] = False

        return equipment, (
            f"设备{equipment.get('设备编号')}已重新派遣至"
            f"「{equipment.get('部署站点')}」，作业状态重置为已部署。"
        )

    def _register_handover(
        self, equipment: dict[str, Any], remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        origin = self._find_station(str(equipment.get("部署站点") or ""))
        if origin is None:
            return None, "设备未挂在已登记站点下，不能登记停用移交"
        if origin.get("status") != "停用移交中":
            return None, (
                f"原站点「{origin.get('站点名称')}」当前状态为「{origin.get('status')}」，"
                "登记移交仅在站点停用移交流程中开放"
            )
        open_order = StationHandoverService.open_order(origin)
        if open_order is None:
            return None, "原站停用交接单缺失，无法登记交接凭据，请先发起停用移交"

        destination, receiver = StationHandoverService.parse_destination(remark)
        target = self._find_station(destination)
        moved_to_station = False
        if target is not None:
            if target["id"] == origin["id"]:
                return None, "移交去向不能是原站点本身"
            if target.get("status") != "运行中":
                return None, (
                    f"接收站点「{target.get('站点名称')}」当前状态为"
                    f"「{target.get('status')}」，仅运行中的站点可接收移交设备"
                )
            # 移交至其他在运行站点：设备随站点继续服役。
            equipment["部署站点"] = target.get("站点名称") or destination
            equipment["status"] = "已部署"
            equipment["pending"] = True
            moved_to_station = True
        else:
            # 回库/报废等非站点去向：设备退出活动部署，按已回收收口。
            equipment["status"] = "已回收"
            equipment["pending"] = False
            if not equipment.get("回收日期"):
                from datetime import date

                equipment["回收日期"] = date.today().isoformat()
            equipment["设备状态"] = f"已移交：{destination}"

        order_no = str(open_order.get("交接单编号"))
        handover_rows = store.rows(HANDOVER_MODULE)
        existing = next(
            (
                row for row in StationHandoverService.station_handover_lines(
                    origin, handover_rows
                )
                if str(row.get("设备编号")) == str(equipment.get("设备编号"))
                and row.get("status") != "已签发"
            ),
            None,
        )
        if existing is None:
            line = StationHandoverService.build_line(
                station=origin,
                equipment=equipment,
                order_no=order_no,
                destination=(
                    str(equipment.get("部署站点")) if moved_to_station else destination
                ),
                receiver=(
                    str(target.get("登记人") or "目标站站务人员")
                    if moved_to_station
                    else receiver
                ),
                operator=str(equipment.get("负责人") or "站务人员"),
                remark=(
                    f"停用移交至{equipment.get('部署站点')}"
                    if moved_to_station
                    else f"停用移交：{destination}"
                ),
            )
            # 设备已回收时，build_line 取的回收日期就是本次交接日期。
            handover_rows.append(line)
        else:
            existing["设备去向"] = (
                str(equipment.get("部署站点")) if moved_to_station else destination
            )
            existing["接收方"] = receiver
        StationHandoverService.refresh_pending(origin, handover_rows)
        origin["待处置部署数"] = StationHandoverService.pending_count(origin)

        remaining = origin["待处置部署数"]
        tail = (
            f"设备转挂「{equipment.get('部署站点')}」继续服役。"
            if moved_to_station
            else f"设备按「{destination}」收口，状态置为已回收。"
        )
        message = (
            f"已在停用交接单{order_no}登记设备{equipment.get('设备编号')}的去向，{tail}"
            f"原站剩余待处置部署 {remaining} 台。"
        )
        return equipment, message
