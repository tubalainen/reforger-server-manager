<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../../api'
import ModFailureAlert from './ModFailureAlert.vue'
import {
  asFailure, EVENT_LABELS, holdText, missingText, PHASE_LABELS, testBootSummary,
} from '../../modCheck'

// The mod check (#270): a test boot on demand, the mods held back after an update
// broke a start, and what the check did after the restarts it watches.
const props = defineProps({
  serverId: { type: [String, Number], required: true },
})

const info = ref(null)
const error = ref('')
const busy = ref(false)

async function load() {
  try {
    info.value = await api(`/api/instances/${props.serverId}/mod-check`)
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}

const boot = computed(() => info.value?.test_boot || null)
const result = computed(() => boot.value?.result || null)
const failure = computed(() => asFailure(result.value))
const finished = computed(() =>
  result.value?.finished_at ? new Date(result.value.finished_at).toLocaleString() : '',
)

// Poll only while a test boot of this server runs.
let timer = null
function schedule() {
  clearTimeout(timer)
  if (boot.value?.running) timer = setTimeout(async () => { await load(); schedule() }, 3000)
}
onMounted(async () => { await load(); schedule() })
onUnmounted(() => clearTimeout(timer))

async function startTest() {
  busy.value = true
  error.value = ''
  try {
    await api(`/api/instances/${props.serverId}/test-boot`, { method: 'POST' })
    await load()
    schedule()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function cancelTest() {
  await api(`/api/instances/${props.serverId}/test-boot`, { method: 'DELETE' })
  await load()
}

async function release(modId) {
  const q = modId ? `?mod_id=${encodeURIComponent(modId)}` : ''
  try {
    await api(`/api/instances/${props.serverId}/mod-holds${q}`, { method: 'DELETE' })
    await load()
  } catch (e) {
    error.value = e.message
  }
}

const events = computed(() => (info.value?.events || []).slice(0, 5))
</script>

<template>
  <div class="card">
    <div class="card-header d-flex flex-wrap justify-content-between align-items-center gap-2 py-2">
      <span class="fw-semibold small">Mod check</span>
      <div class="d-flex gap-2">
        <button
          v-if="boot?.running"
          type="button"
          class="btn btn-sm btn-outline-secondary"
          @click="cancelTest"
        >Cancel test</button>
        <button
          v-else
          type="button"
          class="btn btn-sm btn-outline-primary"
          :disabled="busy || !!boot?.busy_with"
          :title="boot?.busy_with ? `A test boot of ${boot.busy_with.name} is running` : ''"
          @click="startTest"
        >Test mods</button>
      </div>
    </div>
    <div class="card-body small">
      <p class="text-body-secondary mb-2">
        <strong>Test mods</strong> starts this server's mods on a hidden throwaway server
        beside it, with the server files and mods read-only: nothing on this server
        changes, and players on it are not affected. It takes a minute or two.
      </p>
      <div v-if="error" class="alert alert-warning py-1 px-2 mb-2">{{ error }}</div>
      <div v-if="boot?.busy_with" class="text-body-secondary mb-2">
        A test boot of {{ boot.busy_with.name }} is running; one runs at a time.
      </div>

      <div v-if="boot?.running" class="d-flex align-items-center gap-2 mb-2">
        <span class="spinner-border spinner-border-sm" aria-hidden="true"></span>
        <span>{{ PHASE_LABELS[boot.phase] || 'Testing…' }}</span>
      </div>
      <template v-else-if="result">
        <ModFailureAlert v-if="failure" :server-id="serverId" :failures="failure" subject="The test boot" />
        <div
          v-else
          class="mb-2"
          :class="result.result === 'passed' ? 'text-success' : 'text-body-secondary'"
        >
          <span v-if="result.result === 'passed'" aria-hidden="true">✓ </span>{{ testBootSummary(result) }}
          <ul v-if="result.missing?.length" class="mb-0 mt-1">
            <li v-for="m in result.missing" :key="m.modId">{{ missingText(m) }}</li>
          </ul>
          <details v-if="result.last_lines?.length" class="mt-1">
            <summary>The log's last lines</summary>
            <pre class="small mb-0 mt-1 text-wrap">{{ result.last_lines.join('\n') }}</pre>
          </details>
        </div>
        <div v-if="finished" class="text-body-secondary mb-2">Last test: {{ finished }}</div>
      </template>

      <template v-if="info?.holds?.length">
        <div class="fw-semibold mt-2">Held back</div>
        <p class="text-body-secondary mb-1">
          An update of these mods stopped the server, so it runs the version that worked.
          A newer release is tried at the next update restart.
        </p>
        <ul class="list-unstyled mb-1">
          <li v-for="h in info.holds" :key="h.modId" class="d-flex align-items-center gap-2 mb-1">
            <span class="me-auto">{{ holdText(h) }}</span>
            <button type="button" class="btn btn-sm btn-link p-0" @click="release(h.modId)">Release</button>
          </li>
        </ul>
      </template>

      <template v-if="events.length">
        <div class="fw-semibold mt-2">Recent</div>
        <ul class="list-unstyled mb-0">
          <li v-for="(e, i) in events" :key="i" class="mb-1">
            <span class="text-body-secondary">{{ new Date(e.at).toLocaleString() }}</span>
            <span class="badge text-bg-light border ms-1">{{ EVENT_LABELS[e.kind] || e.kind }}</span>
            {{ e.text }}
          </li>
        </ul>
      </template>
      <p v-if="!result && !boot?.running && !events.length && !info?.holds?.length" class="text-body-secondary mb-0">
        After the daily restart with mod updates, a mod update that stops the server is
        rolled back by itself; after a game update, newer mod releases are tried.
        What happened shows here.
      </p>
    </div>
  </div>
</template>
