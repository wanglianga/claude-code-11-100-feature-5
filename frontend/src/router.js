import { createRouter, createWebHistory } from 'vue-router'
import { getToken, getUser, ROLE_HOME } from './lib/api'
import LoginView from './views/LoginView.vue'

const routes = [
  { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
  { path: '/', redirect: () => ROLE_HOME[getUser()?.role] || '/requirements' },
  { path: '/requirements', name: 'requirements', component: () => import('./views/RequirementsView.vue'),
    meta: { title: '需求与排料' } },
  { path: '/requirements/:id', name: 'requirement', component: () => import('./views/RequirementDetailView.vue'),
    meta: { title: '需求详情' } },
  { path: '/picking', name: 'picking', component: () => import('./views/PickingView.vue'),
    meta: { title: '领料扫码' } },
  { path: '/cutting', name: 'cutting', component: () => import('./views/CuttingView.vue'),
    meta: { title: '分刀报工' } },
  { path: '/cutting/:id', name: 'job', component: () => import('./views/CutJobView.vue'),
    meta: { title: '锯切作业' } },
  { path: '/remnants', name: 'remnants', component: () => import('./views/RemnantsView.vue'),
    meta: { title: '余料验收' } },
  { path: '/handover', name: 'handover', component: () => import('./views/HandoverView.vue'),
    meta: { title: '项目签收' } },
  { path: '/inventory', name: 'inventory', component: () => import('./views/InventoryView.vue'),
    meta: { title: '物理库存' } },
  { path: '/inbound', name: 'inbound', component: () => import('./views/InboundReceiptsView.vue'),
    meta: { title: '来料收货与实物' } },
  { path: '/inbound/equity', name: 'inbound-equity', component: () => import('./views/InboundEquityView.vue'),
    meta: { title: '客户权益与加工结转' } },
  { path: '/inbound/auth', name: 'inbound-auth', component: () => import('./views/InboundAuthView.vue'),
    meta: { title: '替代与共同加工授权' } },
  { path: '/inbound/returns', name: 'inbound-returns', component: () => import('./views/InboundReturnsView.vue'),
    meta: { title: '退料办理' } },
  { path: '/inbound/comp', name: 'inbound-comp', component: () => import('./views/InboundCompView.vue'),
    meta: { title: '丢失降级补偿' } },
  { path: '/my-materials', name: 'my-materials', component: () => import('./views/CustomerPortalView.vue'),
    meta: { title: '我的来料权益' } },
  { path: '/simulator', name: 'simulator', component: () => import('./views/SimulatorView.vue'),
    meta: { title: '扫码/锯切模拟端' } },
]

const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach((to) => {
  if (to.meta.public) return true
  if (!getToken()) return { name: 'login', query: { next: to.fullPath } }
  return true
})

export default router
