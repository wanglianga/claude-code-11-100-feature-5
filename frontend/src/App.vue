<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuth, useToast } from './stores'
import { ROLE_LABELS } from './lib/api'

const auth = useAuth()
const toast = useToast()
const route = useRoute()
const router = useRouter()

const navSections = computed(() => {
  const role = auth.role
  if (role === 'customer') {
    return [
      { label: '客户专区', items: [
        { to: '/my-materials', label: '我的来料权益', dot: true },
      ] },
    ]
  }
  const work = []
  if (role === 'planner') {
    work.push({ to: '/requirements', label: '需求与排料', dot: true })
    work.push({ to: '/handover', label: '项目签收', dot: true })
  }
  if (role === 'picker') work.push({ to: '/picking', label: '领料扫码', dot: true })
  if (role === 'cutter') work.push({ to: '/cutting', label: '分刀报工', dot: true })
  if (role === 'inspector') work.push({ to: '/remnants', label: '余料验收', dot: true })
  work.push({ to: '/inventory', label: '物理库存', dot: true })
  work.push({ to: '/simulator', label: '扫码/锯切模拟端', dot: true })
  const sections = [{ label: '工作台', items: work }]
  if (role === 'planner') {
    sections.push({
      label: '来料加工 · 所有权与权益',
      items: [
        { to: '/inbound', label: '来料收货 / 实物', dot: true, exact: true },
        { to: '/inbound/equity', label: '客户权益 / 加工结转', dot: true },
        { to: '/inbound/auth', label: '替代 / 共同加工授权', dot: true },
        { to: '/inbound/returns', label: '退料办理', dot: true },
        { to: '/inbound/comp', label: '丢失 / 降级补偿', dot: true },
      ],
    })
  }
  return sections
})

const isLogin = computed(() => route.name === 'login')

function logout() {
  auth.logout()
  router.push('/login')
}
</script>

<template>
  <router-view v-if="isLogin" />
  <div v-else class="shell">
    <aside class="side">
      <div class="brand">
        <div class="logo"><i>▤</i><span>定尺加工平台</span></div>
        <div class="sub">RECLAIMED STEEL · CUT-TO-LENGTH</div>
      </div>
      <template v-for="section in navSections" :key="section.label">
        <div class="nav-group">{{ section.label }}</div>
        <router-link
          v-for="item in section.items"
          :key="item.to"
          :to="item.to"
          class="nav-link"
          :class="{ active: item.exact ? route.path === item.to : route.path.startsWith(item.to) }"
        >
          <span class="dot" />{{ item.label }}
        </router-link>
      </template>
      <div class="side-foot">
        <div class="who">{{ auth.user?.display_name }}</div>
        <span class="role-chip">{{ ROLE_LABELS[auth.role] || auth.role }}</span>
        <button class="btn ghost sm" style="margin-top:10px;color:#a9b6c9" @click="logout">退出登录</button>
      </div>
    </aside>

    <main class="main">
      <div class="topbar">
        <div class="grow">
          <span class="crumb">{{ ROLE_LABELS[auth.role] }} · {{ route.meta.title || '' }}</span>
        </div>
        <span class="tag outline tiny">锯缝 5mm</span>
        <span class="tag outline tiny">余料门槛 1000mm</span>
      </div>
      <div class="page">
        <router-view />
      </div>
    </main>

    <div class="toast-wrap">
      <div v-for="t in toast.items" :key="t.id" class="toast" :class="t.kind" @click="toast.dismiss(t.id)">
        {{ t.message }}
      </div>
    </div>
  </div>
</template>
