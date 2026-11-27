<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, fmt } from '../lib/api'
import { useToast } from '../stores'
import { entryLabel } from '../lib/inbound'

const toast = useToast()
const tab = ref('recon')
const customers = ref([])
const entries = ref([])
const recon = ref(null)
const orders = ref([])
const materials = ref([])
const processings = ref([])
const loading = ref(true)

const orderForm = ref({ customer_id: null, project_code: 'PRJ-1', grade: 'A', length_mm: 2400 })
const cutForm = ref({ service_order_id: null, material_id: null, length_mm: 2400, idempotency_key: '' })
const busy = ref(false)

async function load() {
  loading.value = true
  try {
    const [eq, rc, os, ms, ps] = await Promise.all([
      api('/inbound/equity'), api('/inbound/reconciliation'),
      api('/inbound/service-orders'), api('/inbound/materials'), api('/inbound/processings'),
    ])
    customers.value = eq.customers
    entries.value = eq.entries
    recon.value = rc
    orders.value = os.orders
    materials.value = ms.materials
    processings.value = ps.processings
    if (!orderForm.value.customer_id && customers.value[0]) orderForm.value.customer_id = customers.value[0].customer.id
  } catch (e) { toast.bad(e.message) } finally { loading.value = false }
}
onMounted(load)

const customerName = (id) => customers.value.find((c) => c.customer.id === id)?.customer.name || `#${id}`
const cuttableMaterials = computed(() => materials.value.filter((m) => ['in_stock', 'partial'].includes(m.status)))

async function createOrder() {
  try {
    const res = await api('/inbound/service-orders', {
      method: 'POST',
      body: {
        customer_id: orderForm.value.customer_id,
        project_code: orderForm.value.project_code,
        grade: orderForm.value.grade,
        items: [{ length_mm: Number(orderForm.value.length_mm), quantity: 1 }],
      },
    })
    toast.good(`服务订单 ${res.code} 已创建`)
    cutForm.value.service_order_id = res.id
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function executeCut() {
  if (!cutForm.value.service_order_id || !cutForm.value.material_id) return toast.bad('请选择服务订单与来源原材')
  busy.value = true
  try {
    const key = cutForm.value.idempotency_key || `WEB-${Date.now()}`
    const res = await api('/inbound/processings', {
      method: 'POST',
      body: {
        service_order_id: Number(cutForm.value.service_order_id),
        material_id: Number(cutForm.value.material_id),
        length_mm: Number(cutForm.value.length_mm),
        idempotency_key: key,
      },
    })
    if (res.duplicate) toast.bad('重复请求：该幂等键已处理，未重复扣减')
    else toast.good(`${res.code} 完成：${res.is_substitution ? '代用结转' : '本客户料'}，消耗 ${res.gross_mm}mm；权益 A/下单客户余额 ${res.balances.order_customer_balance}`)
    cutForm.value.idempotency_key = ''
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>客户权益账与加工结转</h1>
        <p class="lead">
          权益按 <b>客户 × 材质 × 等级</b> 以毫米记账。共同池代用时：物理消耗借记在供料原材权属人头上，
          同时用一笔“下单客户 −、供料客户 +”的结转把代用 mm 移转给供料方 —— 下单客户只扣一次，绝不重复扣除。
        </p>
      </div>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div v-if="loading" class="empty"><span class="spinner" /></div>
    <template v-else>
      <!-- reconciliation -->
      <div class="card" style="margin-bottom:16px">
        <div class="card-body row" style="gap:18px;align-items:center;flex-wrap:wrap">
          <span class="tag" :class="recon.balanced ? 'green' : 'red'" style="font-size:13px;padding:6px 14px">
            {{ recon.balanced ? '✓ 账实一致（守恒）' : '✗ 存在差异' }}
          </span>
          <span class="small muted">{{ recon.identity }}</span>
          <span class="grow" />
          <span class="small">权益合计 <b class="num">{{ fmt(recon.total_equity_mm) }}</b></span>
          <span class="small">在库实物剩余 <b class="num">{{ fmt(recon.total_physical_on_hand_mm) }}</b></span>
          <span class="small">未结丢失索赔 <b class="num">{{ fmt(recon.total_open_lost_claim_mm) }}</b></span>
          <span class="small">退料冻结 <b class="num" style="color:var(--warn)">{{ fmt(recon.total_held_return_mm) }}</b></span>
          <span class="small">可用权益 <b class="num" style="color:var(--good)">{{ fmt(recon.total_available_equity_mm) }}</b></span>
        </div>
        <div class="card-body tight" style="border-top:1px solid var(--line-2)">
          <table>
            <thead><tr><th>材质</th><th class="num">客户权益 Σ</th><th class="num">在库实物剩余</th><th class="num">未结丢失索赔</th><th class="num">差额</th><th>守恒</th></tr></thead>
            <tbody>
              <tr v-for="m in recon.materials" :key="m.material">
                <td class="small">{{ m.material }}</td>
                <td class="num">{{ fmt(m.equity_mm) }}</td>
                <td class="num">{{ fmt(m.physical_on_hand_mm) }}</td>
                <td class="num">{{ fmt(m.open_lost_claim_mm) }}</td>
                <td class="num" :style="m.difference_mm ? 'color:var(--bad)' : ''">{{ fmt(m.difference_mm) }}</td>
                <td><span class="tag tiny" :class="m.balanced ? 'green' : 'red'">{{ m.balanced ? '平衡' : '不平' }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <button class="btn sm" :class="tab==='ledger'?'primary':'ghost'" @click="tab='ledger'">客户权益与逐笔流水</button>
          <button class="btn sm" :class="tab==='cut'?'primary':'ghost'" @click="tab='cut'">服务订单 / 开切结转</button>
          <button class="btn sm" :class="tab==='proc'?'primary':'ghost'" @click="tab='proc'">加工与代用来源记录</button>
        </div>

        <!-- ledger -->
        <div v-if="tab==='ledger'" class="card-body">
          <div class="grid g3" style="margin-bottom:16px">
            <div v-for="c in customers" :key="c.customer.id" class="kpi" style="border:1px solid var(--line-2);border-radius:10px;padding:14px">
              <div class="label">{{ c.customer.code }} · {{ c.customer.name }}</div>
              <div v-for="p in c.pools" :key="p.material+p.grade" class="small" style="margin-top:6px">
                {{ p.grade }}级：余额 <b class="num">{{ fmt(p.balance_mm) }}</b> · 冻结
                <b class="num" style="color:var(--warn)">{{ fmt(p.held_return_mm) }}</b> · 可用
                <b class="num" style="color:var(--good)">{{ fmt(p.available_mm) }}</b> mm
              </div>
            </div>
          </div>
          <table>
            <thead><tr><th>#</th><th>客户</th><th>类型</th><th>摘要</th><th class="num">变动</th><th class="num">余额</th><th>结转组</th></tr></thead>
            <tbody>
              <tr v-for="e in entries" :key="e.id">
                <td class="tiny muted">{{ e.id }}</td>
                <td class="tiny">{{ e.customer_name }}</td>
                <td><span class="tag tiny" :class="e.delta_mm>=0?'green':'amber'">{{ entryLabel(e.entry_type) }}</span></td>
                <td class="tiny">{{ e.memo }}</td>
                <td class="num" :style="e.delta_mm>=0?'color:var(--good)':'color:var(--bad)'"><b>{{ e.delta_mm>0?'+':'' }}{{ fmt(e.delta_mm) }}</b></td>
                <td class="num">{{ fmt(e.balance_after_mm) }}</td>
                <td class="tiny mono muted">{{ e.settlement_group || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- cut console -->
        <div v-else-if="tab==='cut'" class="card-body">
          <div class="grid" style="grid-template-columns:1fr 1fr;gap:16px;align-items:start">
            <div class="card" style="box-shadow:none">
              <div class="card-head"><h3>1. 新建加工服务订单</h3></div>
              <div class="card-body">
                <div class="field" style="margin-bottom:10px"><label>下单客户</label>
                  <select v-model="orderForm.customer_id">
                    <option v-for="c in customers" :key="c.customer.id" :value="c.customer.id">{{ c.customer.code }} · {{ c.customer.name }}</option>
                  </select>
                </div>
                <div class="grid g2">
                  <div class="field"><label>项目/工单号（加工前核对允许项目）</label>
                    <input type="text" v-model="orderForm.project_code" />
                  </div>
                  <div class="field"><label>等级</label>
                    <select v-model="orderForm.grade"><option>A</option><option>B</option><option>C</option></select>
                  </div>
                  <div class="field"><label>定尺长度 mm</label>
                    <input type="number" v-model.number="orderForm.length_mm" />
                  </div>
                </div>
                <button class="btn primary" style="margin-top:12px" @click="createOrder">创建服务订单</button>
              </div>
            </div>

            <div class="card" style="box-shadow:none">
              <div class="card-head"><h3>2. 实际开切 / 消耗与权益结转</h3></div>
              <div class="card-body">
                <div class="field" style="margin-bottom:10px"><label>服务订单</label>
                  <select v-model="cutForm.service_order_id">
                    <option v-for="o in orders" :key="o.id" :value="o.id">{{ o.code }} · {{ o.customer_name }} · {{ o.project_code }} · {{ o.items.map(i=>i.length_mm).join('/') }}</option>
                  </select>
                </div>
                <div class="field" style="margin-bottom:10px"><label>实际来源原材（选他人料即代用，须双向授权+已入池）</label>
                  <select v-model="cutForm.material_id">
                    <option v-for="m in cuttableMaterials" :key="m.id" :value="m.id">
                      {{ m.tag }} · 权属 {{ customerName(m.owner_customer_id) }} · 余 {{ m.remaining_length_mm }}
                      {{ m.pooled ? '· 共同池' : '· 隔离' }}
                    </option>
                  </select>
                </div>
                <div class="grid g2">
                  <div class="field"><label>切出长度 mm（另扣 5 锯缝）</label>
                    <input type="number" v-model.number="cutForm.length_mm" />
                  </div>
                  <div class="field"><label>幂等键（可空=自动）</label>
                    <input type="text" v-model="cutForm.idempotency_key" placeholder="防重复领用/结转" />
                  </div>
                </div>
                <button class="btn primary" style="margin-top:12px" :disabled="busy" @click="executeCut">确认开切并结转</button>
                <p class="tiny muted" style="margin-top:8px">并发领用同一根料时，行锁 + 最新剩余量校验保证只有一根/一次成功；授权在开切前撤销会被拒绝且不扣任何权益。</p>
              </div>
            </div>
          </div>

          <h3 style="margin:18px 0 8px">服务订单</h3>
          <table>
            <thead><tr><th>单号</th><th>客户</th><th>项目</th><th>规格</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="o in orders.slice(0,20)" :key="o.id">
                <td class="mono tiny">{{ o.code }}</td>
                <td class="small">{{ o.customer_name }}</td>
                <td class="tiny">{{ o.project_code }}</td>
                <td class="tiny">{{ o.material }}/{{ o.grade }} · <span v-for="(i,x) in o.items" :key="i.id">{{ x?', ':'' }}{{ i.length_mm }}×{{ i.quantity }}</span></td>
                <td><span class="tag tiny blue">{{ o.status }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- processings -->
        <div v-else>
          <table>
            <thead><tr><th>加工单号</th><th>下单客户</th><th>项目</th><th>成品</th><th>含缝消耗</th><th>来源原材</th><th>供料权属</th><th>性质 / 结转组</th></tr></thead>
            <tbody>
              <tr v-for="p in processings" :key="p.id">
                <td class="mono tiny">{{ p.code }}</td>
                <td class="small">{{ p.customer_name }}</td>
                <td class="tiny">{{ p.project_code }}</td>
                <td class="num">{{ fmt(p.output_length_mm) }}</td>
                <td class="num"><b>{{ fmt(p.gross_mm) }}</b></td>
                <td class="mono tiny">{{ p.material_tag }}</td>
                <td class="tiny">{{ p.material_owner_name }}</td>
                <td>
                  <span class="tag tiny" :class="p.is_substitution ? 'blue' : 'gray'">{{ p.is_substitution ? '获准代用' : '自有隔离料' }}</span>
                  <div class="tiny mono muted">{{ p.settlement_group }}</div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </div>
</template>
