<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, fmt } from '../lib/api'
import { useToast } from '../stores'
import { RECEIPT_STATUS, INBOUND_MAT_STATUS, tagCls, tagLabel } from '../lib/inbound'

const toast = useToast()
const customers = ref([])
const receipts = ref([])
const materials = ref([])
const loading = ref(true)
const scanCode = ref('')
const scanResult = ref(null)

const form = ref({
  customer_id: null, grade: 'A', length: 6000, bars: 1, tag_prefix: '',
  scan_code: '', allowed_projects: '',
})
const busy = ref(false)

async function load() {
  loading.value = true
  try {
    const [c, r, m] = await Promise.all([
      api('/inbound/customers'), api('/inbound/receipts'), api('/inbound/materials'),
    ])
    customers.value = c.customers
    receipts.value = r.receipts
    materials.value = m.materials
    if (!form.value.customer_id && customers.value[0]) form.value.customer_id = customers.value[0].id
  } catch (e) { toast.bad(e.message) } finally { loading.value = false }
}
onMounted(load)

const customerName = (id) => customers.value.find((c) => c.id === id)?.name || `#${id}`

async function submitReceipt() {
  if (!form.value.customer_id) return toast.bad('请选择客户')
  if (!form.value.length || form.value.length <= 0) return toast.bad('请填写实测长度')
  busy.value = true
  try {
    const n = Math.max(1, Number(form.value.bars) || 1)
    const stamp = Date.now().toString(36).slice(-5)
    const items = Array.from({ length: n }, (_, i) => ({
      tag: form.value.tag_prefix
        ? `${form.value.tag_prefix}-${String(i + 1).padStart(2, '0')}`
        : `IN-${form.value.grade}-${form.value.length}-${stamp}${i + 1}`,
      measured_length_mm: Number(form.value.length),
      grade: form.value.grade,
    }))
    const body = {
      customer_id: form.value.customer_id,
      grade: form.value.grade,
      items,
      scan_code: form.value.scan_code || `RC-SCAN-${stamp}`,
      allowed_project_codes: form.value.allowed_projects
        ? form.value.allowed_projects.split(/[,，\s]+/).filter(Boolean) : [],
    }
    const res = await api('/inbound/receipts', { method: 'POST', body })
    toast.good(res.duplicate ? '该收货条码已存在，返回原单（未重复建账）' : `收货单 ${res.receipt.code} 已登记，待客户确认`)
    form.value.tag_prefix = ''; form.value.scan_code = ''
    await load()
  } catch (e) { toast.bad(e.message) } finally { busy.value = false }
}

async function doScan() {
  if (!scanCode.value.trim()) return
  try {
    const res = await api('/inbound/receipts/scan', { method: 'POST', body: { scan_code: scanCode.value.trim() } })
    scanResult.value = res
    toast[res.duplicate ? 'bad' : 'good'](res.duplicate ? '重复扫码：返回已有单据，不重复入账' : '扫码命中收货单')
    await load()
  } catch (e) { scanResult.value = null; toast.bad(e.message) }
}

async function confirm(r) {
  try {
    const res = await api(`/inbound/receipts/${r.id}/confirm`, { method: 'POST', body: { accept: true } })
    toast.good(res.duplicate ? '该单已确认过，未重复加权益' : '客户确认完成，实测长度/等级/数量已核对，权益入账')
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function togglePool(m) {
  try {
    await api(`/inbound/materials/${m.id}/pool`, { method: 'POST', body: { pooled: !m.pooled } })
    toast.good(m.pooled ? '已移出共同池，恢复逐根隔离' : '已纳入共同加工池（该客户须已有有效授权）')
    await load()
  } catch (e) { toast.bad(e.message) }
}

const defectFor = ref({})
async function addDefect(m) {
  const raw = defectFor.value[m.id]
  if (!raw) return toast.bad('请按 起-止:原因 填写缺陷，如 2000-2200:内部夹渣')
  const match = String(raw).match(/(\d+)\s*-\s*(\d+)\s*[:：]?\s*(.*)/)
  if (!match) return toast.bad('格式应为 起-止:原因')
  try {
    await api(`/inbound/materials/${m.id}/defects`, {
      method: 'POST',
      body: { zones: [{ start_mm: Number(match[1]), end_mm: Number(match[2]), reason: match[3] || '隐蔽缺陷' }] },
    })
    toast.good('缺陷/禁切区已补录，开切守卫将拦截跨越该区域的切割')
    defectFor.value[m.id] = ''
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function loadDemo() {
  try {
    const res = await api('/inbound/demo/ab', { method: 'POST' })
    if (res.already_loaded) toast.push('题样 A/B 已载入过，直接打开“客户权益/加工结转”查看', 'info')
    else toast.good(`题样完成：A权益${res.balances.A} / B权益${res.balances.B}，实物余 ${res.physical['DEMO-A-6000_remaining']}+${res.physical['DEMO-B-6000_remaining']}`)
    await load()
  } catch (e) { toast.bad(e.message) }
}

const pendingCount = computed(() => receipts.value.filter((r) => r.status === 'registered').length)
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>来料收货与实际物料</h1>
        <p class="lead">
          客户自带原材与加工中心<b>自有库存严格分账</b>：这里的每一根料都带客户权属、实测长度、等级与保管方式（逐根隔离 / 共同池）。
          客户确认实测长度、等级与自带数量后，毫米权益才入账。收货单/物理编号重复扫码不会产生第二根料或第二笔权益。
        </p>
      </div>
      <button class="btn primary" @click="loadDemo">一键载入题样 A/B（共同加工后）</button>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div v-if="loading" class="empty"><span class="spinner" /></div>
    <template v-else>
      <div class="grid g4" style="margin-bottom:16px">
        <div class="kpi"><div class="label">来料实物（根/段）</div><div class="value">{{ materials.length }}</div></div>
        <div class="kpi"><div class="label">待客户确认收货单</div><div class="value" style="color:#a45b00">{{ pendingCount }}</div></div>
        <div class="kpi"><div class="label">共同池物料</div><div class="value" style="color:#1f5fbf">{{ materials.filter(m=>m.pooled).length }}</div></div>
        <div class="kpi"><div class="label">逐根隔离物料</div><div class="value">{{ materials.filter(m=>!m.pooled).length }}</div></div>
      </div>

      <div class="grid" style="grid-template-columns: 1.1fr .9fr; gap:16px; align-items:start">
        <!-- new receipt -->
        <div class="card">
          <div class="card-head"><h3>登记来料收货单</h3></div>
          <div class="card-body">
            <div class="grid g2">
              <label class="field"><label>客户</label>
                <select v-model="form.customer_id">
                  <option v-for="c in customers" :key="c.id" :value="c.id">{{ c.code }} · {{ c.name }}</option>
                </select>
              </label>
              <label class="field"><label>等级</label>
                <select v-model="form.grade"><option>A</option><option>B</option><option>C</option></select>
              </label>
              <label class="field"><label>每根实测长度 mm</label>
                <input type="number" v-model.number="form.length" min="1" />
              </label>
              <label class="field"><label>自带数量（根数）</label>
                <input type="number" v-model.number="form.bars" min="1" />
              </label>
              <label class="field"><label>物理编号前缀（可空=自动）</label>
                <input type="text" v-model="form.tag_prefix" placeholder="如 C-A" />
              </label>
              <label class="field"><label>收货条码/扫码号（可空=自动）</label>
                <input type="text" v-model="form.scan_code" placeholder="重复扫码用同一条码" />
              </label>
            </div>
            <label class="field" style="margin-top:10px"><label>允许用于的项目 code（逗号分隔，可空=不限）</label>
              <input type="text" v-model="form.allowed_projects" placeholder="如 PRJ-1, PRJ-2" />
            </label>
            <div class="row" style="margin-top:14px">
              <button class="btn primary" :disabled="busy" @click="submitReceipt">登记收货（待客户确认）</button>
            </div>
          </div>
        </div>

        <!-- scan -->
        <div class="card">
          <div class="card-head"><h3>收货单扫码（幂等）</h3></div>
          <div class="card-body">
            <div class="scan-row row" style="gap:8px">
              <input type="text" v-model="scanCode" placeholder="扫描/输入收货条码，如 DEMO-AB-A" @keyup.enter="doScan" />
              <button class="btn primary" @click="doScan">扫码</button>
            </div>
            <div v-if="scanResult" class="small" style="margin-top:10px;padding:10px;border-radius:8px"
                 :style="scanResult.duplicate ? 'background:var(--bad-soft);color:var(--bad)' : 'background:var(--good-soft);color:var(--good)'">
              {{ scanResult.duplicate ? '⚠ 重复扫码' : '✓ 首次扫码' }}：
              {{ scanResult.kind === 'receipt' ? '收货单 ' + scanResult.code : '来料编号 ' + scanResult.tag }}
              （内部 id {{ scanResult.receipt_id || scanResult.material_id }}）——重复扫码不重复建账。
            </div>
            <p class="tiny muted" style="margin-top:10px">可使用演示条码 <b>DEMO-AB-A</b> / <b>DEMO-AB-B</b>（先点右上角“载入题样”）。</p>
          </div>
        </div>
      </div>

      <!-- receipts -->
      <div class="card" style="margin-top:16px">
        <div class="card-head"><h3 class="grow">收货单与客户确认</h3></div>
        <div class="card-body tight">
          <div v-if="!receipts.length" class="empty small">暂无收货单。</div>
          <table v-else>
            <thead><tr><th>收货单/条码</th><th>客户</th><th>根数</th><th>实测总长</th><th>允许项目</th><th>扫码次数</th><th>状态</th><th></th></tr></thead>
            <tbody>
              <tr v-for="r in receipts" :key="r.id">
                <td><div class="mono small" style="font-weight:650">{{ r.code }}</div><div class="tiny muted mono">{{ r.scan_code }}</div></td>
                <td class="small">{{ r.customer?.code }} · {{ r.customer?.name }}</td>
                <td class="num">{{ r.items.length }}</td>
                <td class="num">{{ fmt(r.confirmation_snapshot?.total_length_mm ?? r.items.reduce((s,m)=>s+m.measured_length_mm,0)) }}</td>
                <td class="tiny">{{ (r.allowed_project_codes||[]).join(', ') || '不限' }}</td>
                <td class="num">{{ r.scan_count }}</td>
                <td><span class="tag tiny" :class="tagCls(RECEIPT_STATUS, r.status)">{{ tagLabel(RECEIPT_STATUS, r.status) }}</span></td>
                <td style="text-align:right">
                  <button v-if="r.status !== 'confirmed'" class="btn sm primary" @click="confirm(r)">代客户确认</button>
                  <span v-else class="tiny muted">{{ r.confirmation_snapshot?.quantity }}根已确认</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- materials -->
      <div class="card" style="margin-top:16px">
        <div class="card-head"><h3 class="grow">来料实际物料台账（独立于自有库存 bars）</h3>
          <span class="tiny muted">剩余 / 预占 / 可分配 三列分列</span>
        </div>
        <div class="card-body tight">
          <div v-if="!materials.length" class="empty small">暂无来料实物。</div>
          <table v-else>
            <thead><tr><th>物理编号</th><th>权属客户</th><th>材质/等级</th><th>实测</th><th>剩余</th><th>退料预占</th><th>可分配</th><th>保管</th><th>状态</th><th>补录隐蔽缺陷</th><th></th></tr></thead>
            <tbody>
              <tr v-for="m in materials" :key="m.id">
                <td class="mono small" style="font-weight:650">{{ m.tag }}
                  <div v-if="m.kind === 'return_segment'" class="tiny muted">退料裁出段</div>
                </td>
                <td class="tiny">{{ customerName(m.owner_customer_id) }}</td>
                <td class="small">{{ m.material }} <span class="tag outline tiny">{{ m.grade }}</span></td>
                <td class="num small">{{ fmt(m.measured_length_mm) }}</td>
                <td class="num small"><b>{{ fmt(m.remaining_length_mm) }}</b></td>
                <td class="num small" :style="m.reserved_mm ? 'color:var(--warn)' : ''">{{ fmt(m.reserved_mm) }}</td>
                <td class="num small">{{ fmt(m.promiseable_mm) }}</td>
                <td><span class="tag tiny" :class="m.pooled ? 'blue' : 'gray'">{{ m.pooled ? '共同池' : '隔离' }}</span></td>
                <td><span class="tag tiny" :class="tagCls(INBOUND_MAT_STATUS, m.status)">{{ tagLabel(INBOUND_MAT_STATUS, m.status) }}</span></td>
                <td>
                  <input v-if="['in_stock','partial','downgraded'].includes(m.status)" type="text"
                         v-model="defectFor[m.id]" placeholder="2000-2200:夹渣" style="width:150px"
                         @keyup.enter="addDefect(m)" />
                  <span v-else class="tiny muted">—</span>
                </td>
                <td style="white-space:nowrap;text-align:right">
                  <button v-if="['in_stock','partial'].includes(m.status)" class="btn sm ghost" @click="addDefect(m)">记缺陷</button>
                  <button class="btn sm ghost" @click="togglePool(m)">{{ m.pooled ? '移出池' : '纳入池' }}</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </div>
</template>
