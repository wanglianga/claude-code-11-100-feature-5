<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, fmt, mm } from '../lib/api'
import { useToast } from '../stores'
import {
  RECEIPT_STATUS, AUTH_STATUS, RETURN_STATUS, CASE_STATUS,
  entryLabel, tagCls, tagLabel,
} from '../lib/inbound'

const toast = useToast()
const data = ref(null)
const loading = ref(true)
const tab = ref('equity')

const authForm = ref({ grade: 'A', counterparty_id: null, project_codes: '', same_grade_only: true })
const returnForm = ref({ requested_mm: 1000, reason: '' })
const busy = ref(false)

async function load() {
  loading.value = true
  try {
    data.value = await api('/my/overview')
  } catch (e) {
    toast.bad(e.message)
  } finally {
    loading.value = false
  }
}
onMounted(load)

const totalAvailable = computed(() =>
  (data.value?.pools || []).reduce((s, p) => s + p.available_mm, 0))
const totalBalance = computed(() =>
  (data.value?.pools || []).reduce((s, p) => s + p.balance_mm, 0))
const totalHeld = computed(() =>
  (data.value?.pools || []).reduce((s, p) => s + p.held_return_mm, 0))

async function confirmReceipt(r) {
  busy.value = true
  try {
    await api(`/my/receipts/${r.id}/confirm`, { method: 'POST', body: { accept: true } })
    toast.good(`收货单 ${r.code} 已确认，实测长度/等级/数量核对无误，权益已入账`)
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

async function createAuth() {
  busy.value = true
  try {
    const body = {
      grade: authForm.value.grade,
      same_grade_only: authForm.value.same_grade_only,
      pool_existing: true,
      project_codes: authForm.value.project_codes
        ? authForm.value.project_codes.split(/[,，\s]+/).filter(Boolean) : [],
      counterparty_id: authForm.value.counterparty_id || null,
    }
    await api('/my/authorizations', { method: 'POST', body })
    toast.good('已由客户本人签署共同加工/代用授权')
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

async function revokeAuth(a) {
  if (!window.confirm(`确认撤销授权 ${a.code}？仅约束尚未执行的加工，已交付成品与权益移转保留。`)) return
  try {
    await api(`/my/authorizations/${a.id}/revoke`, { method: 'POST', body: { reason: '客户页面撤销' } })
    toast.good('授权已撤销；此前已完成的代用结转保持不变')
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function requestReturn() {
  if (!returnForm.value.requested_mm || returnForm.value.requested_mm <= 0) {
    toast.bad('请填写大于 0 的申请长度'); return
  }
  busy.value = true
  try {
    await api('/my/returns', { method: 'POST', body: { ...returnForm.value } })
    toast.good('退料申请已提交，加工中心将编制具体可交付原材/裁切段并最终批准')
    returnForm.value = { requested_mm: 1000, reason: '' }
    tab.value = 'returns'
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

const tabs = [
  { k: 'equity', l: '我的权益流水' },
  { k: 'receipts', l: '来料收货确认' },
  { k: 'auth', l: '混用/代用授权' },
  { k: 'work', l: '加工与代用来源' },
  { k: 'returns', l: '退料进度' },
  { k: 'cases', l: '补偿案件' },
]
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>我的来料权益</h1>
        <p class="lead">
          这里只显示本客户的数据。自带原材的<b>所有权、可用权益（毫米）、实际实物</b>与加工服务订单分开记账、逐笔可追：
          每一根料的收货确认、加工消耗、获准代用的权益移转、退料裁切锯缝与补偿都能查到。
          系统不会替您同意与其他客户混用材料。
        </p>
      </div>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div v-if="loading" class="empty"><span class="spinner" /></div>
    <template v-else-if="data">
      <div class="grid g4" style="margin-bottom:16px">
        <div class="kpi">
          <div class="label">权益余额合计</div>
          <div class="value">{{ mm(totalBalance) }}</div>
          <div class="tiny muted">按材质/等级权益池合计</div>
        </div>
        <div class="kpi">
          <div class="label">可用权益</div>
          <div class="value" style="color:#1a7f5a">{{ mm(totalAvailable) }}</div>
          <div class="tiny muted">可申请退料/继续加工</div>
        </div>
        <div class="kpi">
          <div class="label">退料批准冻结</div>
          <div class="value" style="color:#a45b00">{{ mm(totalHeld) }}</div>
          <div class="tiny muted">已批准但尚未真实交还</div>
        </div>
        <div class="kpi">
          <div class="label">客户编号</div>
          <div class="value" style="font-size:18px">{{ data.customer.code }}</div>
          <div class="tiny muted">{{ data.customer.name }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-head" style="flex-wrap:wrap">
          <button v-for="t in tabs" :key="t.k" class="btn sm"
                  :class="tab === t.k ? 'primary' : 'ghost'" @click="tab = t.k">{{ t.l }}</button>
        </div>
        <div class="card-body">

          <!-- equity ledger -->
          <div v-if="tab === 'equity'">
            <div v-if="data.pools.length" class="row" style="gap:12px;margin-bottom:14px;flex-wrap:wrap">
              <span v-for="p in data.pools" :key="p.material + p.grade" class="tag outline" style="font-size:12.5px;padding:4px 10px">
                {{ p.material }} · {{ p.grade }}级：余额 <b class="num">{{ fmt(p.balance_mm) }}</b>
                / 冻结 <b class="num">{{ fmt(p.held_return_mm) }}</b>
                / 可用 <b class="num" style="color:var(--good)">{{ fmt(p.available_mm) }}</b> mm
              </span>
            </div>
            <div v-if="!data.entries.length" class="empty small">暂无权益流水。</div>
            <table v-else>
              <thead><tr><th>#</th><th>时间</th><th>类型</th><th>摘要</th><th class="num">变动 mm</th><th class="num">结转后余额</th><th>结转组</th></tr></thead>
              <tbody>
                <tr v-for="e in data.entries" :key="e.id">
                  <td class="tiny muted">{{ e.id }}</td>
                  <td class="tiny muted">{{ e.created_at ? new Date(e.created_at).toLocaleString('zh-CN') : '—' }}</td>
                  <td><span class="tag tiny" :class="e.delta_mm >= 0 ? 'green' : 'amber'">{{ entryLabel(e.entry_type) }}</span></td>
                  <td class="small">{{ e.memo }}</td>
                  <td class="num" :style="e.delta_mm >= 0 ? 'color:var(--good);font-weight:650' : 'color:var(--bad);font-weight:650'">
                    {{ e.delta_mm > 0 ? '+' : '' }}{{ fmt(e.delta_mm) }}
                  </td>
                  <td class="num"><b>{{ fmt(e.balance_after_mm) }}</b></td>
                  <td class="tiny mono muted">{{ e.settlement_group || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- receipts -->
          <div v-else-if="tab === 'receipts'">
            <div v-if="!data.receipts.length" class="empty small">暂无来料收货单。</div>
            <div v-for="r in data.receipts" :key="r.id" class="card" style="box-shadow:none;margin-bottom:12px">
              <div class="card-head">
                <div class="grow">
                  <b class="mono">{{ r.code }}</b>
                  <span class="tag tiny" :class="tagCls(RECEIPT_STATUS, r.status)" style="margin-left:8px">
                    {{ tagLabel(RECEIPT_STATUS, r.status) }}
                  </span>
                  <span class="tiny muted" style="margin-left:10px">扫码 {{ r.scan_code }} · 已扫 {{ r.scan_count }} 次</span>
                </div>
                <button v-if="r.status === 'registered' || r.status === 'disputed'"
                        class="btn sm primary" :disabled="busy" @click="confirmReceipt(r)">
                  客户确认实测/等级/数量
                </button>
              </div>
              <div class="card-body tight">
                <table>
                  <thead><tr><th>物理编号</th><th>材质/等级</th><th>标称</th><th>我方实测</th><th>当前剩余</th><th>保管方式</th></tr></thead>
                  <tbody>
                    <tr v-for="m in r.items" :key="m.id">
                      <td class="mono small">{{ m.tag }}</td>
                      <td class="small">{{ m.material }} <span class="tag outline tiny">{{ m.grade }}</span></td>
                      <td class="num small">{{ fmt(m.nominal_length_mm) }}</td>
                      <td class="num small"><b>{{ fmt(m.measured_length_mm) }}</b></td>
                      <td class="num small">{{ fmt(m.remaining_length_mm) }}</td>
                      <td><span class="tag tiny" :class="m.pooled ? 'blue' : 'gray'">{{ m.pooled ? '共同加工池' : '逐根隔离' }}</span></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <!-- auth -->
          <div v-else-if="tab === 'auth'">
            <div class="alert" style="background:var(--brand-soft);border:1px solid #c5dbf7;border-radius:8px;padding:10px 12px;margin-bottom:14px" >
              <span class="small">只有您本人可以同意混用。签署后，同材质同级（或您许可的等级）、等量约定下，双方可从共同池取料，
                系统按实际消耗在双方权益间做一次结转；撤销只对尚未开切的加工生效。</span>
            </div>
            <div class="card" style="box-shadow:none;margin-bottom:14px">
              <div class="card-head"><h3>签署新的共同加工 / 代用授权</h3></div>
              <div class="card-body">
                <div class="grid g3">
                  <label class="field"><label>等级</label>
                    <select v-model="authForm.grade"><option>A</option><option>B</option><option>C</option></select>
                  </label>
                  <label class="field"><label>限定项目（逗号分隔，可空=不限）</label>
                    <input type="text" v-model="authForm.project_codes" placeholder="如 PRJ-1, PRJ-2" />
                  </label>
                  <label class="field"><label>指定对方客户 ID（可空=共同池全体已授权客户）</label>
                    <input type="number" v-model="authForm.counterparty_id" placeholder="留空为开放共同池" />
                  </label>
                </div>
                <div class="row" style="margin-top:12px">
                  <label class="small row" style="gap:6px"><input type="checkbox" v-model="authForm.same_grade_only" /> 仅同级替代</label>
                  <button class="btn primary" :disabled="busy" @click="createAuth">我已阅读并同意，签署授权</button>
                </div>
              </div>
            </div>
            <table v-if="data.authorizations.length">
              <thead><tr><th>授权号</th><th>材质/等级</th><th>范围</th><th>项目限定</th><th>状态</th><th>同意时间</th><th></th></tr></thead>
              <tbody>
                <tr v-for="a in data.authorizations" :key="a.id">
                  <td class="mono small">{{ a.code }}</td>
                  <td class="small">{{ a.material }} · {{ a.grade }}</td>
                  <td class="tiny">{{ a.counterparty ? '指定 ' + a.counterparty.code : '开放共同池' }}<br/>
                    <span class="muted">{{ a.same_grade_only ? '仅同级' : '许可等级 ' + (a.allowed_grades||[]).join('/') }}</span></td>
                  <td class="tiny">{{ (a.project_codes||[]).join(', ') || '不限项目' }}</td>
                  <td><span class="tag tiny" :class="tagCls(AUTH_STATUS, a.status)">{{ tagLabel(AUTH_STATUS, a.status) }}</span></td>
                  <td class="tiny muted">{{ a.consented_at ? new Date(a.consented_at).toLocaleString('zh-CN') : '—' }}</td>
                  <td style="text-align:right">
                    <button v-if="a.status === 'active'" class="btn sm ghost" @click="revokeAuth(a)">撤销代用</button>
                  </td>
                </tr>
              </tbody>
            </table>
            <div v-else class="empty small">您还没有签署任何混用授权 —— 您的来料将始终逐根隔离。</div>
          </div>

          <!-- work provenance -->
          <div v-else-if="tab === 'work'">
            <h3 style="margin-bottom:10px">加工服务订单</h3>
            <div v-if="!data.orders.length" class="empty small">暂无服务订单。</div>
            <div v-for="o in data.orders" :key="o.id" class="small" style="margin-bottom:10px">
              <span class="mono"><b>{{ o.code }}</b></span>
              <span class="tag outline tiny" style="margin:0 6px">{{ o.project_code }}</span>
              {{ o.material }} · {{ o.grade }} ·
              <span v-for="(i,idx) in o.items" :key="i.id">{{ idx ? '，' : '' }}{{ fmt(i.length_mm) }}mm ×{{ i.quantity }}</span>
            </div>
            <h3 style="margin:16px 0 10px">每笔成品来自哪根料（代用可追溯）</h3>
            <table v-if="data.processings.length">
              <thead><tr><th>加工单号</th><th>项目</th><th>成品长度</th><th>锯缝</th><th>实际来源原材</th><th>供料权属</th><th>是否获准代用</th></tr></thead>
              <tbody>
                <tr v-for="p in data.processings" :key="p.id">
                  <td class="mono tiny">{{ p.code }}</td>
                  <td class="tiny">{{ p.project_code }}</td>
                  <td class="num small">{{ fmt(p.output_length_mm) }}</td>
                  <td class="num tiny">{{ p.kerf_mm }}</td>
                  <td class="mono small">{{ p.material_tag }}</td>
                  <td class="tiny">{{ p.material_owner_name }}</td>
                  <td>
                    <span v-if="p.is_substitution" class="tag blue tiny">别人的获准代用料 · 已结转 {{ fmt(p.gross_mm) }}mm</span>
                    <span v-else class="tag gray tiny">本客户隔离料</span>
                  </td>
                </tr>
              </tbody>
            </table>
            <div v-else class="empty small">暂无加工记录。</div>
          </div>

          <!-- returns -->
          <div v-else-if="tab === 'returns'">
            <div class="card" style="box-shadow:none;margin-bottom:14px">
              <div class="card-head"><h3>申请退料</h3></div>
              <div class="card-body row" style="align-items:flex-end;gap:12px;flex-wrap:wrap">
                <label class="field" style="width:200px"><label>希望领回的净长度 mm</label>
                  <input type="number" v-model.number="returnForm.requested_mm" min="1" />
                </label>
                <label class="field grow" style="min-width:240px"><label>说明（整根退回 / 裁段等）</label>
                  <input type="text" v-model="returnForm.reason" placeholder="如：申请从完整长料裁出 3590mm 一段" />
                </label>
                <button class="btn primary" :disabled="busy" @click="requestReturn">提交退料申请</button>
              </div>
              <div class="card-body" style="padding-top:0">
                <p class="tiny muted">提交后由加工中心指定<b>具体原材或裁切段</b>并最终批准；真实裁切时新增锯缝也从您的权益扣除。
                  未真实裁切/交还前，状态不会显示“已交还”；无法分出合格实物时会转待协商。</p>
              </div>
            </div>

            <div v-if="!data.returns.length" class="empty small">暂无退料单。</div>
            <div v-for="r in data.returns" :key="r.id" class="card" style="box-shadow:none;margin-bottom:12px">
              <div class="card-head">
                <div class="grow">
                  <b class="mono">{{ r.code }}</b>
                  <span class="tag tiny" :class="tagCls(RETURN_STATUS, r.status)" style="margin-left:8px">
                    {{ tagLabel(RETURN_STATUS, r.status) }}
                  </span>
                  <span class="tiny muted" style="margin-left:10px">申请 {{ fmt(r.requested_mm) }}mm · 权益成本 {{ fmt(r.equity_cost_mm) }}mm（含锯缝 {{ fmt(r.kerf_total_mm) }}）</span>
                </div>
                <div class="small">
                  已真实交还：<b :style="r.returned_net_mm ? 'color:var(--good)' : 'color:var(--ink-3)'">{{ fmt(r.returned_net_mm) }}</b> mm
                </div>
              </div>
              <div class="card-body tight">
                <table v-if="r.allocations.length">
                  <thead><tr><th>交付物</th><th>来源实物</th><th>净长度</th><th>裁取锯缝</th><th>状态</th></tr></thead>
                  <tbody>
                    <tr v-for="a in r.allocations" :key="a.id">
                      <td><span class="tag outline tiny">{{ a.kind === 'whole' ? '整根/整段' : '裁切段' }}</span></td>
                      <td class="mono small">{{ a.material_tag }}</td>
                      <td class="num small">{{ fmt(a.length_mm) }}</td>
                      <td class="num tiny">{{ a.kerf_mm ? fmt(a.kerf_mm) : '—' }}</td>
                      <td class="tiny">{{ a.status }}</td>
                    </tr>
                  </tbody>
                </table>
                <p v-if="r.status === 'negotiation'" class="small" style="padding:10px 12px;color:var(--bad)">
                  待协商：{{ r.negotiation_reason }}（额度记录不等于已交还，请与加工中心确定替代实物/补偿）
                </p>
              </div>
            </div>
          </div>

          <!-- cases -->
          <div v-else-if="tab === 'cases'">
            <table v-if="data.cases.length">
              <thead><tr><th>案件号</th><th>类型</th><th>来料</th><th>受影响权益</th><th>状态</th><th>处理方式</th><th>说明</th></tr></thead>
              <tbody>
                <tr v-for="c in data.cases" :key="c.id">
                  <td class="mono tiny">{{ c.code }}</td>
                  <td class="small">{{ { lost:'丢失', degraded:'降级', hidden_defect:'隐蔽缺陷' }[c.incident_type] || c.incident_type }}</td>
                  <td class="mono tiny">{{ c.material_ref || '—' }} <span v-if="c.grade_to">→{{ c.grade_to }}级</span></td>
                  <td class="num"><b>{{ fmt(c.affected_equity_mm) }}</b> mm</td>
                  <td><span class="tag tiny" :class="tagCls(CASE_STATUS, c.status)">{{ tagLabel(CASE_STATUS, c.status) }}</span></td>
                  <td class="tiny">{{ c.resolution_type === 'cash_settle' ? '现金理赔' : c.resolution_type === 'replace_material' ? '补料 ' + fmt(c.compensate_mm) + 'mm' : '—' }}</td>
                  <td class="tiny muted">{{ c.description }}</td>
                </tr>
              </tbody>
            </table>
            <div v-else class="empty small">暂无补偿案件。</div>
          </div>

        </div>
      </div>
    </template>
  </div>
</template>
