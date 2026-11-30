/**
 * 需要补充说明才能执行的动作：
 * - 重新派遣：备注填写目标站点（站点编号或站点名称）；
 * - 登记移交：备注填写设备去向，可带接收方，形如「设备中心仓库/仓管员王五」
 *   或移交至其他在运行站点「S2海站/相邻站站务人员」。
 */
export type RemarkActionMeta = {
  hint: string
  placeholder: string
  required: boolean
}

export const REMARK_ACTIONS: Record<string, RemarkActionMeta> = {
  重新派遣: {
    hint: "请填写目标站点（站点编号或站点名称），仅运行中的站点可接收设备",
    placeholder: "例如：S2海站",
    required: true,
  },
  登记移交: {
    hint: "请填写设备去向，可在斜杠后注明接收方；移交至其他在运行站点时设备随站服役",
    placeholder: "例如：设备中心仓库/仓管员王五，或 S2海站/相邻站站务人员",
    required: true,
  },
}
