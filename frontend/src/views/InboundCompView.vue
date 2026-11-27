<script setup>
import { onMounted, ref } from 'vue'
import { api, fmt } from '../lib/api'
import { useToast } from '../stores'
import { CASE_STATUS, INCIDENT_TYPE, tagCls, tagLabel } from '../lib/inbound'

const toast = useToast()
const cases = ref([])
const customers = ref([])
const materials = ref([])
const loading = ref(true)
const form = ref({
  customer_id: null, incident_type: 'lost', material_id: null,
  affected_equity_mm: null, grade_to: 'B', description: '',
})

async function load() {
  loading.value = true
  try {
    const [cs, c, m] = await Promise.all([
      api('/inbound/compensations'), api('/inbound/customers'), api('/inbound/materials'),
    ])
    cases.value = cs.cases
    customers.value = c.customers
    materials.value = m.materials
    if (!form.value.customer_id && customers.value[0]) form.value.customer_id = customers.value[0].id
  } catch (e) { toast.bad(e.message) } finally { loading.value = false }
}
onMounted(load)

const customerName = (id) => customers.value.find((c) => c.id === id)?.name || `#${id}`

function onPickMaterial(id) {
  const m = materials.value.find((x) => x.id === Number(id))
  if (m) {
    form.value.affected_equity_mm = m.remaining_length_mm
    form.value.customer_id = m.customer_id
  }
}

async function fileCase() {
  try {
    await api('/inbound/compensations', { method: 'POST', body: { ...form.value, material_id: form.value.material_id || null } })
    toast.good('补偿案件已按受影响权益长度立案')
    form.value.description = ''
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function resolve(c, type) {
  let body = { resolution_type: type }
  if (type === 'cash_settle') {
    const yuan = window.prompt('现金/赔偿金额（元），将核销对应受影响权益', '1800')
    if (yuan === null) return
    body.amount_cents = Math.round(Number(yuan) * 100) || 0
  } else {
    const mm = window.prompt('补料长度 mm（默认=受影响权益，恒等守恒）', String(c.affected_equity_mm))
    if (mm === null) return
    body.compensate_mm = Number(mm)
  }
  try {
    await api(`/inbound/compensations/${c.id}/resolve`, { method: 'POST', body })
    toast.good(type === 'cash_settle' ? '已现金理赔并核销权益' : '已补料入库，权益恢复实物支撑')
    await load()
  } catch (e) { toast.bad(e.message) }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>丢失 / 降级 / 隐蔽缺陷补偿</h1>
        <p class="lead">
          来料丢失或降级时，按当时<b>受影响的客户权益毫米数</b>建立补偿案件。丢失料转状态、不再计入在库实物，
          未结案件作为对账恒等式中的索赔项；处理方式可为<b>等量补料</b>（实物回补、权益不变）或
          <b>现金理赔并核销对应权益</b>。客户可在自己的页面逐笔看到案件。
        </p>
      </div>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h3>立案</h3></div>
      <div class="card-body">
        <div class="grid g4">
          <label class="field"><label>客户</label>
            <select v-model="form.customer_id">
              <option v-for="c in customers" :key="c.id" :value="c.id">{{ c.code }} · {{ c.name }}</option>
            </select>
          </label>
          <label class="field"><label>类型</label>
            <select v-model="form.incident_type">
              <option value="lost">丢失</option>
              <option value="degraded">降级</option>
              <option value="hidden_defect">隐蔽缺陷</option>
            </select>
          </label>
          <label class="field"><label>涉及来料实物</label>
            <select v-model="form.material_id" @change="onPickMaterial($event.target.value)">
              <option :value="null">— 不指定 —</option>
              <option v-for="m in materials" :key="m.id" :value="m.id">{{ m.tag }}（{{ customerName(m.customer_id) }}，余 {{ fmt(m.remaining_length_mm) }}）</option>
            </select>
          </label>
          <label class="field"><label>受影响权益 mm</label>
            <input type="number" v-model.number="form.affected_equity_mm" />
          </label>
          <label v-if="form.incident_type==='degraded'" class="field"><label>降级后等级</label>
            <select v-model="form.grade_to"><option>A</option><option>B</option><option>C</option></select>
          </label>
        </div>
        <label class="field" style="margin-top:10px"><label>情况说明</label>
          <input type="text" v-model="form.description" placeholder="如：吊装跌落丢失 / 探伤发现内裂 / 锈蚀降级" />
        </label>
        <button class="btn primary" style="margin-top:12px" @click="fileCase">建立补偿案件</button>
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="grow">补偿案件</h3></div>
      <div class="card-body tight">
        <div v-if="loading" class="empty small"><span class="spinner" /></div>
        <table v-else-if="cases.length">
          <thead><tr><th>案件号</th><th>客户</th><th>类型</th><th>来料</th><th class="num">受影响权益</th><th>状态</th><th>处理</th><th>说明</th><th></th></tr></thead>
          <tbody>
            <tr v-for="c in cases" :key="c.id">
              <td class="mono tiny">{{ c.code }}</td>
              <td class="small">{{ c.customer?.code }}</td>
              <td><span class="tag outline tiny">{{ INCIDENT_TYPE[c.incident_type] || c.incident_type }}</span></td>
              <td class="mono tiny">{{ c.material_ref || '—' }}<span v-if="c.grade_to"> →{{ c.grade_to }}</span></td>
              <td class="num"><b>{{ fmt(c.affected_equity_mm) }}</b></td>
              <td><span class="tag tiny" :class="tagCls(CASE_STATUS,c.status)">{{ tagLabel(CASE_STATUS,c.status) }}</span></td>
              <td class="tiny">
                <span v-if="c.resolution_type==='cash_settle'">现金 ¥{{ (c.amount_cents/100).toFixed(2) }} · 核销 {{ fmt(c.affected_equity_mm) }}mm</span>
                <span v-else-if="c.resolution_type==='replace_material'">补料 {{ fmt(c.compensate_mm) }}mm</span>
                <span v-else class="muted">未处理</span>
              </td>
              <td class="tiny muted">{{ c.description }}</td>
              <td style="text-align:right;white-space:nowrap">
                <template v-if="c.status !== 'compensated'">
                  <button class="btn sm" @click="resolve(c,'replace_material')">等量补料</button>
                  <button class="btn sm ghost" @click="resolve(c,'cash_settle')">现金理赔</button>
                </template>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="empty small">暂无补偿案件。</div>
      </div>
    </div>
  </div>
</template>
