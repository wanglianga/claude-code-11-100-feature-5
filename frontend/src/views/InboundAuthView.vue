<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../lib/api'
import { useToast } from '../stores'
import { AUTH_STATUS, tagCls, tagLabel } from '../lib/inbound'

const toast = useToast()
const auths = ref([])
const customers = ref([])
const loading = ref(true)
const form = ref({ customer_id: null, grade: 'A', counterparty_id: null, project_codes: '', same_grade_only: true })

async function load() {
  loading.value = true
  try {
    const [a, c] = await Promise.all([api('/inbound/authorizations'), api('/inbound/customers')])
    auths.value = a.authorizations
    customers.value = c.customers
    if (!form.value.customer_id && customers.value[0]) form.value.customer_id = customers.value[0].id
  } catch (e) { toast.bad(e.message) } finally { loading.value = false }
}
onMounted(load)

async function invite() {
  try {
    await api('/inbound/authorizations', {
      method: 'POST',
      body: {
        customer_id: form.value.customer_id,
        grade: form.value.grade,
        same_grade_only: form.value.same_grade_only,
        counterparty_id: form.value.counterparty_id || null,
        project_codes: form.value.project_codes ? form.value.project_codes.split(/[,，\s]+/).filter(Boolean) : [],
      },
    })
    toast.good('已创建“待客户本人同意”的授权邀请；员工不能替客户同意混用')
    await load()
  } catch (e) { toast.bad(e.message) }
}

async function revoke(a) {
  const reason = window.prompt('撤销原因（只约束尚未执行的加工）', '客户要求撤销')
  if (reason === null) return
  try {
    await api(`/inbound/authorizations/${a.id}/revoke`, { method: 'POST', body: { reason } })
    toast.good('授权已撤销；已交付成品与已结转权益保留')
    await load()
  } catch (e) { toast.bad(e.message) }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div class="grow">
        <h1>替代 / 共同加工授权</h1>
        <p class="lead">
          只有<b>双方都存在有效授权</b>时，才能把一方订单的成品从另一方的共同池原材切出（获准代用）。
          员工只能建立“待同意”邀请，<b>必须客户用自己的账号在“我的来料权益”里本人签署</b>；
          未接受共同加工的客户，其来料始终逐根隔离，系统不会为提高利用率擅自纳入。
        </p>
      </div>
      <button class="btn" @click="load">刷新</button>
    </div>

    <div class="alert" style="background:var(--brand-soft);border:1px solid #c5dbf7;border-radius:10px;padding:12px 14px;margin-bottom:16px">
      <b class="small">演示客户账号：</b>
      <span class="small">客户A <code>customera / cust123</code>　·　客户B <code>customerb / cust123</code>
      （退出后用客户账号登录，即可本人签署授权、确认实测、申请退料并逐笔追踪）</span>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h3>新建授权邀请（待客户本人同意）</h3></div>
      <div class="card-body">
        <div class="grid g4">
          <label class="field"><label>授权客户</label>
            <select v-model="form.customer_id">
              <option v-for="c in customers" :key="c.id" :value="c.id">{{ c.code }} · {{ c.name }}</option>
            </select>
          </label>
          <label class="field"><label>等级</label>
            <select v-model="form.grade"><option>A</option><option>B</option><option>C</option></select>
          </label>
          <label class="field"><label>指定对方（可空=开放共同池）</label>
            <select v-model="form.counterparty_id">
              <option :value="null">开放共同池</option>
              <option v-for="c in customers.filter(x=>x.id!==form.customer_id)" :key="c.id" :value="c.id">{{ c.code }}</option>
            </select>
          </label>
          <label class="field"><label>项目限定（逗号分隔，可空）</label>
            <input type="text" v-model="form.project_codes" placeholder="PRJ-1, PRJ-2" />
          </label>
        </div>
        <div class="row" style="margin-top:12px;justify-content:space-between">
          <label class="small row" style="gap:6px"><input type="checkbox" v-model="form.same_grade_only" /> 仅接受等量同级替代</label>
          <button class="btn primary" @click="invite">建立邀请</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="grow">全部授权</h3></div>
      <div class="card-body tight">
        <div v-if="loading" class="empty small"><span class="spinner" /></div>
        <table v-else-if="auths.length">
          <thead><tr><th>授权号</th><th>授权客户</th><th>对方/池</th><th>材质/等级</th><th>替代范围</th><th>项目</th><th>状态</th><th>同意时间</th><th></th></tr></thead>
          <tbody>
            <tr v-for="a in auths" :key="a.id">
              <td class="mono tiny">{{ a.code }}</td>
              <td class="small">{{ a.customer?.code }} · {{ a.customer?.name }}</td>
              <td class="tiny">{{ a.counterparty ? a.counterparty.code : '开放共同池' }}</td>
              <td class="small">{{ a.material }} · {{ a.grade }}</td>
              <td class="tiny">{{ a.same_grade_only ? '仅同级' : (a.allowed_grades||[]).join('/') }} · 等量约定</td>
              <td class="tiny">{{ (a.project_codes||[]).join(',') || '不限' }}</td>
              <td><span class="tag tiny" :class="tagCls(AUTH_STATUS,a.status)">{{ tagLabel(AUTH_STATUS,a.status) }}</span></td>
              <td class="tiny muted">{{ a.consented_at ? new Date(a.consented_at).toLocaleString('zh-CN') : '—' }}</td>
              <td style="text-align:right">
                <button v-if="a.status==='active'" class="btn sm ghost" @click="revoke(a)">撤销</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="empty small">暂无授权。可先到“来料收货”一键载入题样 A/B（会自动建立双方已接受的授权）。</div>
      </div>
    </div>
  </div>
</template>
