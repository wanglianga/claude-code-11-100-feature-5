// Display maps for the customer-supplied-material (来料加工) domain.

export const RECEIPT_STATUS = {
  registered: { label: '待客户确认', cls: 'amber' },
  confirmed: { label: '已确认·权益入账', cls: 'green' },
  disputed: { label: '客户有异议', cls: 'red' },
  cancelled: { label: '已取消', cls: 'gray' },
}

export const INBOUND_MAT_STATUS = {
  pending: { label: '待确认', cls: 'amber' },
  in_stock: { label: '在库', cls: 'green' },
  partial: { label: '加工中/有余段', cls: 'blue' },
  consumed: { label: '已耗尽', cls: 'gray' },
  returned: { label: '整根已退', cls: 'green' },
  delivered: { label: '裁段已交付', cls: 'green' },
  lost: { label: '丢失', cls: 'red' },
  scrapped: { label: '报废', cls: 'red' },
  downgraded: { label: '已降级', cls: 'amber' },
}

export const AUTH_STATUS = {
  pending: { label: '待客户本人同意', cls: 'amber' },
  active: { label: '有效·已授权', cls: 'green' },
  revoked: { label: '已撤销', cls: 'red' },
}

export const RETURN_STATUS = {
  draft: { label: '草稿·编制分配', cls: 'gray' },
  approved: { label: '已批准·待裁切交还', cls: 'amber' },
  delivered: { label: '已真实交还', cls: 'green' },
  negotiation: { label: '待协商', cls: 'red' },
  cancelled: { label: '已取消', cls: 'gray' },
}

export const CASE_STATUS = {
  open: { label: '已立案', cls: 'amber' },
  assessed: { label: '已评估', cls: 'blue' },
  approved: { label: '已批准', cls: 'blue' },
  compensated: { label: '已处理', cls: 'green' },
  rejected: { label: '已驳回', cls: 'red' },
}

export const INCIDENT_TYPE = {
  lost: '丢失',
  degraded: '降级',
  hidden_defect: '隐蔽缺陷',
}

export const ENTRY_TYPE = {
  receipt: { label: '来料收货', sign: '+' },
  consume: { label: '加工消耗(供料方)', sign: '-' },
  substitution_transfer_out: { label: '代用消耗/权益转出', sign: '-' },
  substitution_transfer_in: { label: '代用权益转入', sign: '+' },
  return_deliver: { label: '退料交付', sign: '-' },
  return_kerf: { label: '退料裁取锯缝', sign: '-' },
  compensation_in: { label: '补偿长度入账', sign: '+' },
  compensation_writeoff: { label: '理赔权益核销', sign: '-' },
  grade_transfer_out: { label: '降级权益转出', sign: '-' },
  grade_transfer_in: { label: '降级权益转入', sign: '+' },
  adjust: { label: '实测调整', sign: '±' },
}

export function entryLabel(t) {
  return ENTRY_TYPE[t]?.label || t
}
export function tagCls(map, key) {
  return (map[key] || { cls: 'gray' }).cls
}
export function tagLabel(map, key) {
  return (map[key] || { label: key }).label
}
