<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, fmt } from '../lib/api'
import { useToast } from '../stores'
import { RETURN_STATUS, INBOUND_MAT_STATUS, tagCls, tagLabel } from '../lib/inbound'

const toast = useToast()
const returns = ref([])
const customers = ref([])
const materials = ref([])
const selectedId = ref(null)
const detail = ref(null)
const loading = ref(true)

const createForm = ref({ customer_id: null, requested_mm: 3590, grade: 'A', return_kind: 'cut_segment', reason: '' })
const allocRows = ref([])
const addRow = ref({ material_id: null, kind: 'segment', length_mm: 3590 })
const suggest = ref(null)
const busy = ref(false)

async function load() {
  loading.value = true
  try {
    const [r, c, m] = await Promise.all([
      api('/inbound/returns'), api('/inbound/customers'), api('/inbound/materials'),
    ])
    returns.value = r.returns
    customers.value = c.customers
    materials.value = m.materials
    if (!createForm.value.customer_id && customers.value[0]) createForm.value.customer_id = customers.value[0].id
    if (selectedId.value) await open(selectedId.value, true)
  } catch (e) { toast.bad(e.message) } finally { loading.value = false }
}
onMounted(load)

const selected = computed(() => detail.value)
const customerName = (id) => customers.value.find((c) => c.id === id)?.name || `#${id}`
const materialTag = (id) => materials.value.find((m) => m.id === id)?.tag || `#${id}`
const deliverableMaterials = computed(() =>
  materials.value.filter((m) => ['in_stock', 'partial', 'downgraded'].includes(m.status)))

async function open(id, silent = false) {
  try {
    detail.value = await api(`/inbound/returns/${id}`)
    selectedId.value = id
    if (['draft', 'negotiation'].includes(detail.value.status)) {
      allocRows.value = detail.value.allocations.map((a) => ({
        material_id: a.material_id, kind: a.kind, length_mm: a.length_mm,
      }))
    } else {
      allocRows.value = []
    }
    suggest.value = null
  } catch (e) { if (!silent) toast.bad(e.message) }
}

async function createReturn() {
  try {
    const r = await api('/inbound/returns', { method: 'POST', body: { ...createForm.value } })
    toast.good(`退料申请 ${r.code} 已创建（草稿），请指定具体交付实物`)
    selectedId.value = r.id
    await load()
    await open(r.id)
  } catch (e) { toast.bad(e.message) }
}

function addAllocRow() {
  if (!addRow.value.material_id) return toast.bad('请选择来源原材')
  allocRows.value.push({ ...addRow.value })
}
function removeRow(i) { allocRows.value.splice(i, 1) }

async function saveAllocations() {
  if (!selectedId.value) return
  try {
    const r = await api(`/inbound/returns/${selectedId.value}/allocations`, {
      method: 'POST', body: { allocations: allocRows.value },
    })
    detail.value = r
    toast.good('具体交付分配已保存（尚未批准、未冻结权益）')
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function doSuggest() {
  if (!detail.value) return
  try {
    suggest.value = await api('/inbound/returns/suggest', {
      method: 'POST',
      body: { customer_id: detail.value.customer_id, material: detail.value.material,
              grade: detail.value.grade, want_mm: detail.value.requested_mm || detail.value.equity_cost_mm || 1 },
    })
    if (suggest.value.feasible) {
      allocRows.value = suggest.value.allocations.map((a) => ({ ...a }))
      toast.good('已求出一组可交付材料，可保存后批准')
    } else {
      toast.bad(`无法形成合格实物：${suggest.value.next_action || suggest.value.reason}`)
    }
  } catch (e) { toast.bad(e.message) }
}

async function approve() {
  busy.value = true
  try {
    detail.value = await api(`/inbound/returns/${selectedId.value}/approve`, { method: 'POST' })
    toast.good('具体退料单已最终批准：实物长度与对应权益已冻结，但尚未显示为交还')
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

async function deliver() {
  busy.value = true
  try {
    const res = await api(`/inbound/returns/${selectedId.value}/deliver`, {
      method: 'POST', body: { idempotency_key: `WEB-RT-${selectedId.value}-${Date.now()}` },
    })
    if (res.duplicate) toast.bad('重复交还请求，未重复扣权益')
    else toast.good(`已真实裁切/交还：权益扣减 ${res.equity_deducted_mm}mm（含新锯缝），客户余额 ${res.balance_after_mm}mm`)
    await load()
    await open(selectedId.value)
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

async function negotiate() {
  const reason = window.prompt('转待协商原因', '无法立即按权益分出合格实物')
  if (reason === null) return
  try {
    detail.value = await api(`/inbound/returns/${selectedId.value}/negotiate`, { method: 'POST', body: { reason } })
    toast.push('已转待协商；额度记录不会被当作已交还', 'info')
    await load()
  } catch (e) { toast.bad(e.message) }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>退料办理</h1>
        <p class="lead">
          退料必须落到<b>具体可交付的原材或裁出段</b>并经最终批准；从长料裁段会新生一道锯缝（5mm），同样从领取人权益扣除。
          批准只冻结，<b>真实裁切/客户签收后才扣权益并显示“已交还”</b>；无法按权益分出合格实物时转待协商，绝不把额度当成交还。
        </p>
      </div>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div class="grid" style="grid-template-columns:360px 1fr;gap:16px;align-items:start">
      <!-- list + create -->
      <div>
        <div class="card" style="margin-bottom:16px">
          <div class="card-head"><h3>新建退料申请</h3></div>
          <div class="card-body">
            <label class="field" style="margin-bottom:10px"><label>客户</label>
              <select v-model="createForm.customer_id">
                <option v-for="c in customers" :key="c.id" :value="c.id">{{ c.code }} · {{ c.name }}</option>
              </select>
            </label>
            <div class="grid g2">
              <label class="field"><label>等级</label>
                <select v-model="createForm.grade"><option>A</option><option>B</option><option>C</option></select>
              </label>
              <label class="field"><label>希望净长度 mm</label>
                <input type="number" v-model.number="createForm.requested_mm" />
              </label>
            </div>
            <label class="field" style="margin-top:10px"><label>类型</label>
              <select v-model="createForm.return_kind">
                <option value="cut_segment">裁切段</option>
                <option value="whole_bar">整根/整段退回</option>
              </select>
            </label>
            <button class="btn primary block" style="margin-top:12px" @click="createReturn">创建草稿退料单</button>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h3>退料单列表</h3></div>
          <div class="card-body tight">
            <div v-if="loading" class="empty small"><span class="spinner" /></div>
            <div v-for="r in returns" :key="r.id"
                 @click="open(r.id)"
                 style="padding:10px 14px;border-bottom:1px solid var(--line-2);cursor:pointer"
                 :style="selectedId===r.id ? 'background:var(--brand-soft)' : ''">
              <div class="mono small" style="font-weight:650">{{ r.code }}</div>
              <div class="tiny muted">{{ r.customer?.code }} · 申请 {{ fmt(r.requested_mm) }} · 已还 {{ fmt(r.returned_net_mm) }}</div>
              <span class="tag tiny" :class="tagCls(RETURN_STATUS,r.status)" style="margin-top:4px">{{ tagLabel(RETURN_STATUS,r.status) }}</span>
            </div>
            <div v-if="!returns.length" class="empty small">暂无退料单。</div>
          </div>
        </div>
      </div>

      <!-- detail -->
      <div v-if="selected" class="card">
        <div class="card-head">
          <div class="grow">
            <h3 class="mono">{{ selected.code }}</h3>
            <div class="tiny muted" style="margin-top:3px">
              {{ selected.customer?.code }} · {{ selected.material }}/{{ selected.grade }} ·
              申请 {{ fmt(selected.requested_mm) }}mm · 权益成本 {{ fmt(selected.equity_cost_mm) }}mm
              （净 {{ fmt(selected.deliver_length_mm) }} + 锯缝 {{ fmt(selected.kerf_total_mm) }}）
            </div>
          </div>
          <span class="tag" :class="tagCls(RETURN_STATUS,selected.status)">{{ tagLabel(RETURN_STATUS,selected.status) }}</span>
        </div>

        <div class="card-body">
          <div class="row" style="gap:18px;margin-bottom:14px;flex-wrap:wrap">
            <div class="kpi" style="box-shadow:none;border:1px solid var(--line-2);padding:10px 16px">
              <div class="label">已真实交还净长度</div>
              <div class="value" :style="selected.returned_net_mm ? 'color:var(--good)' : 'color:var(--ink-3)'">
                {{ fmt(selected.returned_net_mm) }}<span class="unit">mm</span>
              </div>
            </div>
            <div class="kpi" style="box-shadow:none;border:1px solid var(--line-2);padding:10px 16px">
              <div class="label">状态口径</div>
              <div class="small" style="margin-top:6px">
                {{ selected.status === 'delivered' ? '已裁切/签收，权益已扣'
                  : selected.status === 'approved' ? '已冻结实物与权益，尚未裁切，不能显示为已交还'
                  : selected.status === 'negotiation' ? '分不出合格实物，待协商'
                  : '草稿，尚未冻结' }}
              </div>
            </div>
          </div>

          <!-- existing allocations -->
          <table style="margin-bottom:14px">
            <thead><tr><th>交付物</th><th>来源实物</th><th class="num">净长度</th><th class="num">锯缝</th><th class="num">权益成本</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="a in selected.allocations" :key="a.id">
                <td><span class="tag outline tiny">{{ a.kind === 'whole' ? '整根/整段' : '裁切段' }}</span></td>
                <td class="mono small">{{ a.material_tag }}</td>
                <td class="num">{{ fmt(a.length_mm) }}</td>
                <td class="num">{{ a.kerf_mm ? fmt(a.kerf_mm) : '—' }}</td>
                <td class="num"><b>{{ fmt(a.equity_cost_mm) }}</b></td>
                <td class="tiny">{{ a.status }}</td>
              </tr>
              <tr v-if="!selected.allocations.length"><td colspan="6" class="empty small">尚未指定具体交付材料。</td></tr>
            </tbody>
          </table>

          <!-- draft editor -->
          <template v-if="['draft','negotiation'].includes(selected.status)">
            <div class="card" style="box-shadow:none;background:#fafbfd;margin-bottom:12px">
              <div class="card-body">
                <div class="row" style="gap:10px;align-items:flex-end;flex-wrap:wrap">
                  <label class="field" style="min-width:260px"><label>从哪根实际来料出</label>
                    <select v-model="addRow.material_id">
                      <option v-for="m in deliverableMaterials" :key="m.id" :value="m.id">
                        {{ m.tag }} · 权属{{ customerName(m.owner_customer_id) }} ·
                        余{{ fmt(m.remaining_length_mm) }}/可分配{{ fmt(m.promiseable_mm) }} ·
                        {{ tagLabel(INBOUND_MAT_STATUS, m.status) }}
                      </option>
                    </select>
                  </label>
                  <label class="field"><label>方式</label>
                    <select v-model="addRow.kind"><option value="segment">裁切段</option><option value="whole">整根/整段</option></select>
                  </label>
                  <label v-if="addRow.kind==='segment'" class="field" style="width:150px"><label>段长 mm</label>
                    <input type="number" v-model.number="addRow.length_mm" />
                  </label>
                  <button class="btn" @click="addAllocRow">加入分配</button>
                  <button class="btn ghost" @click="doSuggest">自动试算可交付组</button>
                </div>

                <table v-if="allocRows.length" style="margin-top:12px">
                  <thead><tr><th>来源物料</th><th>方式</th><th>段长</th><th></th></tr></thead>
                  <tbody>
                    <tr v-for="(row,i) in allocRows" :key="i">
                      <td class="mono tiny">{{ materialTag(row.material_id) }}</td>
                      <td class="tiny">{{ row.kind === 'whole' ? '整根/整段（无新锯缝）' : '裁切段（+5 锯缝）' }}</td>
                      <td class="num">{{ row.kind === 'whole' ? '整段' : fmt(row.length_mm) }}</td>
                      <td style="text-align:right"><button class="btn sm ghost" @click="removeRow(i)">移除</button></td>
                    </tr>
                  </tbody>
                </table>
                <div v-if="suggest && !suggest.feasible" class="tiny" style="color:var(--bad);margin-top:8px">
                  试算不可行：{{ suggest.reason }} —— {{ suggest.next_action }}
                </div>

                <div class="row" style="margin-top:14px;gap:10px">
                  <button class="btn" @click="saveAllocations">保存分配</button>
                  <button class="btn primary" :disabled="busy || !allocRows.length" @click="approve">最终批准具体退料单</button>
                  <button class="btn ghost" @click="negotiate">无法分出合格实物 → 转待协商</button>
                </div>
              </div>
            </div>
          </template>

          <!-- approved actions -->
          <div v-if="selected.status==='approved'" class="row" style="gap:10px">
            <button class="btn primary" :disabled="busy" @click="deliver">真实裁切 / 客户签收（扣新增锯缝与权益）</button>
            <button class="btn ghost" @click="negotiate">改判待协商（释放冻结）</button>
          </div>

          <div v-if="selected.status==='negotiation'" class="alert small"
               style="background:var(--bad-soft);color:var(--bad);border-radius:8px;padding:10px 12px;margin-bottom:10px">
            待协商原因：{{ selected.negotiation_reason }}。可重新编制可行分配后批准。
          </div>
        </div>
      </div>

      <div v-else class="card"><div class="empty">从左侧选择或新建一张退料单。</div></div>
    </div>
  </div>
</template>
