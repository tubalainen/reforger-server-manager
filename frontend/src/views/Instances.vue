<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import DeleteServerDialog from '../components/DeleteServerDialog.vue'
import CleanStartDialog from '../components/server/CleanStartDialog.vue'
import Sparkline from '../components/Sparkline.vue'
import StageBadge from '../components/StageBadge.vue'
import { startServerFilesDownload } from '../jobs'
import { groupByStage, versionOptions } from '../stages'
import { hosterKeyHeaders, hosterKeyRequired } from '../hosterKey'
import { formatBytes, formatUptime } from '../format'
import { attentionItems, branchLabel, modsDownload } from '../overview'
import { serverStatus } from '../status'

// The Servers overview (#189): host totals, one list of what needs attention, and a
// row per server with its live numbers and quick actions. Everything on it comes
// from /api/instances/summary, so it costs one request per poll however many
// servers there are.

const router = useRouter()

const summary = ref(null)
const servers = computed(() => summary.value?.servers || [])
// New Arma server releases the hourly check found (#177).
const updates = ref([])
const autoDownload = ref(false)
const templates = ref([])
const templatesLoaded = ref(false)
// What an action (start, stop, …) ran into. It stays until dismissed or the
// next action: the summary reloads every 5 s, and clearing it there wiped a
// failure before anyone could read it (#223).
const error = ref('')
// The summary itself could not be loaded; the next good reload clears it.
const loadError = ref('')
const showCreate = ref(false)
const orphanedData = ref('')
const create = reactive({
  name: '', template_id: null, template_version: null, branch: 'stable',
  customPorts: false, game_port: null, a2s_port: null, rcon_port: null,
  busy: false, error: '',
  // HOSTER_KEY in the host's .env: then only the host may add servers.
  needsKey: false, key: '',
})
let poll = null

async function load() {
  try {
    summary.value = await api('/api/instances/summary')
    loadError.value = ''
  } catch (e) {
    loadError.value = e.message
  }
  try {
    const auto = await api('/api/serverfiles/auto-update')
    autoDownload.value = auto.auto_download
    updates.value = auto.branches.filter((b) => b.update_available)
  } catch {
    /* keep last */
  }
}

async function loadTemplates() {
  try {
    templates.value = await api('/api/templates')
  } catch (e) {
    create.error = e.message
  } finally {
    templatesLoaded.value = true
  }
}

// --- Totals and their sparklines ----------------------------------------------
const history = computed(() => summary.value?.history || [])
const series = (key) => history.value.map((p) => p[key])
const fmtMem = (n) => formatBytes(n, { empty: '—' })

const totals = computed(() => {
  const s = summary.value
  if (!s) return []
  return [
    {
      key: 'running',
      label: 'Online',
      value: s.running,
      unit: ` / ${s.total} server${s.total === 1 ? '' : 's'}`,
      values: series('running'),
    },
    { key: 'players', label: 'Players', value: s.players_total, unit: '', values: series('players') },
    {
      key: 'cpu',
      label: 'CPU · all servers',
      value: s.cpu_percent != null ? s.cpu_percent : '—',
      unit: s.cpu_percent != null ? '%' : '',
      values: series('cpu_percent'),
      title: "Each server's share of this whole machine, added up",
    },
    {
      key: 'mem',
      label: 'Memory · all servers',
      value: fmtMem(s.mem_bytes),
      unit: '',
      values: series('mem_bytes'),
    },
  ]
})

// --- Needs attention ------------------------------------------------------------
const attention = computed(() => attentionItems(servers.value, updates.value, autoDownload.value))

const ATTENTION_BUTTON = {
  restart: 'Restart',
  update: 'Update server files',
  'server-files': 'Server files',
  settings: 'Choose a template',
  console: 'Open Console',
}

function runAttention(item) {
  const a = item.action
  if (a.kind === 'restart') {
    const s = servers.value.find((x) => x.id === a.id)
    if (s) action(s, 'restart')
  } else if (a.kind === 'update') {
    updateNow(a.branch)
  } else if (a.kind === 'settings' || a.kind === 'console') {
    router.push({ name: 'instance-detail', params: { id: a.id, tab: a.kind } })
  } else {
    router.push({ name: 'server-files' })
  }
}

// Start the branch's download, then open System › Server files, which picks up the
// running job and streams its progress and log (#177).
async function updateNow(branch) {
  error.value = ''
  try {
    if (!(await startServerFilesDownload(branch))) return
  } catch (e) {
    error.value = e.message
    return
  }
  router.push({ name: 'server-files' })
}

// --- Table ----------------------------------------------------------------------
// Stop/start/restart the user asked for but that is still in flight, per server.
const pending = reactive({})

function rowStatus(s) {
  return serverStatus(s.status, s.server_state, pending[s.id])
}
function dotClass(s) {
  return rowStatus(s).cls.replace('text-bg-', 'bg-')
}
const isRunning = (s) => s.status === 'running'

function playersText(s) {
  const max = s.max_players != null ? ` / ${s.max_players}` : ''
  return `${isRunning(s) && s.players != null ? s.players : '—'}${max}`
}
function playersFill(s) {
  if (!isRunning(s) || s.players == null || !s.max_players) return 0
  return Math.min(100, Math.round((s.players / s.max_players) * 100))
}
const fmtFps = (s) => (s.server_fps != null ? Math.round(s.server_fps) : '—')
const fmtCpu = (s) => (s.cpu_percent != null ? `${s.cpu_percent}%` : '—')
const fmtUp = (s) => (isRunning(s) ? formatUptime(s.uptime_seconds) : '—')
// The backend renders "YYYY-MM-DD HH:MM" in the server's local time; the time of day
// is what matters in a table, the full label goes in the tooltip.
const fmtNext = (s) => (s.next_restart ? s.next_restart.slice(11) : '—')
const scenarioOf = (s) =>
  s.template_id == null ? 'No template selected' : s.scenario_name || s.template_name || '—'

// Start after a switch to another template asks what of the old one's data to
// clear first; the dialog then starts the server.
const cleanStart = ref(null)
async function cleanStarted() {
  cleanStart.value = null
  await load()
}

async function action(s, verb) {
  if (verb === 'start' && s.template_switched) {
    cleanStart.value = s
    return
  }
  pending[s.id] = verb
  error.value = ''
  try {
    await api(`/api/instances/${s.id}/${verb}`, { method: 'POST' })
    await load()
  } catch (e) {
    error.value = e.message
  } finally {
    delete pending[s.id]
  }
}

// Restarting everything disconnects every player on the host, so it asks first.
const running = computed(() => servers.value.filter(isRunning))
const restartAll = reactive({ open: false, busy: false })
async function confirmRestartAll() {
  restartAll.busy = true
  await Promise.all(running.value.map((s) => action(s, 'restart')))
  restartAll.busy = false
  restartAll.open = false
}

// --- New server -----------------------------------------------------------------
async function openCreate() {
  create.name = ''
  create.branch = 'stable'
  create.error = ''
  create.key = ''
  const [needsKey] = await Promise.all([hosterKeyRequired(), loadTemplates()])
  create.needsKey = needsKey
  // Prod first (#223): a golden template is the usual start for a new server.
  create.template_id = groupByStage(templates.value)[0]?.items[0]?.id ?? null
  create.template_version = null
  showCreate.value = true
}

async function submitCreate() {
  if (!create.name.trim() || !create.template_id) return
  create.busy = true
  create.error = ''
  try {
    const body = { name: create.name, template_id: create.template_id, branch: create.branch }
    if (create.template_version != null) body.template_version = create.template_version
    if (create.customPorts) {
      body.game_port = create.game_port
      body.a2s_port = create.a2s_port
      body.rcon_port = create.rcon_port
    }
    const made = await api('/api/instances', {
      method: 'POST', body, headers: hosterKeyHeaders(create.key),
    })
    // The id this server was given may have belonged to a deleted one whose data
    // was kept. It has been moved out of the way rather than adopted — say where
    // it went, or its owner would never find it again (#187).
    orphanedData.value = made.orphaned_data || ''
    showCreate.value = false
    create.key = ''
    await load()
  } catch (e) {
    create.error = e.message
  } finally {
    create.busy = false
  }
}

// --- Delete ---------------------------------------------------------------------
const deleting = ref(null)
async function onDeleted() {
  deleting.value = null
  await load()
}

const hasTemplates = computed(() => templates.value.length > 0)
const createVersions = computed(() =>
  versionOptions(templates.value.find((t) => t.id === create.template_id)),
)

onMounted(async () => {
  await Promise.all([load(), loadTemplates()])
  poll = setInterval(load, 5000)
})
onUnmounted(() => clearInterval(poll))
</script>

<template>
  <div class="container">
    <div class="d-flex flex-wrap align-items-center gap-3 mb-3">
      <div class="me-auto">
        <h1 class="h3 mb-0">Servers</h1>
        <div v-if="summary && summary.total" class="text-secondary small">
          {{ summary.total }} server{{ summary.total === 1 ? '' : 's' }} ·
          {{ summary.running }} online · {{ summary.players_total }}
          player{{ summary.players_total === 1 ? '' : 's' }}
        </div>
      </div>
      <button
        v-if="servers.length"
        class="btn btn-outline-secondary"
        :disabled="!running.length"
        :title="running.length ? '' : 'No server is running'"
        @click="restartAll.open = true"
      >Restart all running</button>
      <button class="btn btn-primary" @click="openCreate">New server</button>
    </div>

    <div v-if="error" class="alert alert-warning py-2 d-flex align-items-start gap-2">
      <span class="flex-grow-1">{{ error }}</span>
      <button type="button" class="btn-close" aria-label="Dismiss" @click="error = ''"></button>
    </div>
    <div v-if="loadError" class="alert alert-warning py-2">{{ loadError }}</div>

    <div v-if="orphanedData" class="alert alert-info py-2 small d-flex gap-2 align-items-start">
      <span>
        This server was given an id that a deleted server had used, and that server's
        stored data — its world and its backups — was still on disk. It has been moved
        to <code class="text-break">{{ orphanedData }}</code> rather than handed to the
        new server, which starts empty. Nothing was deleted.
      </span>
      <button class="btn-close ms-auto" aria-label="Dismiss" @click="orphanedData = ''"></button>
    </div>

    <!-- Nothing to show yet: point at the one next step. -->
    <div v-if="summary && !servers.length" class="card text-center py-5">
      <div class="card-body">
        <template v-if="templatesLoaded && !hasTemplates">
          <h2 class="h5">Start in the Library</h2>
          <p class="text-secondary mb-3">
            A server runs a template: the scenario, its mods and settings. Build one first.
          </p>
          <router-link class="btn btn-primary" :to="{ name: 'template-new' }">New template</router-link>
        </template>
        <template v-else>
          <h2 class="h5">No servers yet</h2>
          <p class="text-secondary mb-3">
            Create one from a template to run an Arma Reforger server in its own container.
          </p>
          <button class="btn btn-primary" @click="openCreate">New server</button>
        </template>
      </div>
    </div>

    <template v-else-if="summary">
      <!-- Host totals, each with the last hour as a sparkline -->
      <div class="rsm-tiles mb-3">
        <div v-for="t in totals" :key="t.key" class="rsm-tile" :title="t.title">
          <div class="small text-secondary">{{ t.label }}</div>
          <div class="rsm-tile-value">
            {{ t.value }}<span class="rsm-tile-unit">{{ t.unit }}</span>
          </div>
          <Sparkline class="text-primary" :values="t.values" :label="`${t.label}, last hour`" />
        </div>
      </div>

      <!-- One list for the whole host, each line with the button that fixes it -->
      <div v-if="attention.length" class="card mb-3">
        <div class="card-header py-2 fw-semibold small">
          Needs attention · {{ attention.length }}
        </div>
        <ul class="list-group list-group-flush">
          <li
            v-for="item in attention"
            :key="item.key"
            class="list-group-item d-flex align-items-start gap-2 py-2"
          >
            <span class="rsm-dot rsm-dot-text bg-warning" aria-hidden="true"></span>
            <div class="d-flex flex-wrap align-items-center gap-2 flex-grow-1">
              <span class="me-auto">
                <strong>{{ item.subject }}</strong>
                <span class="text-secondary"> · {{ item.text }}</span>
              </span>
              <button
                class="btn btn-sm btn-outline-secondary"
                :disabled="item.action.kind === 'restart' && !!pending[item.action.id]"
                @click="runAttention(item)"
              >{{ ATTENTION_BUTTON[item.action.kind] }}</button>
            </div>
          </li>
        </ul>
      </div>

      <!-- A row per server -->
      <div class="card">
        <table class="table rsm-fleet align-middle mb-0">
          <thead>
            <tr class="small">
              <th scope="col">Server</th>
              <th scope="col">Status</th>
              <th scope="col">Players</th>
              <th scope="col" class="text-end">FPS</th>
              <th scope="col" class="text-end">CPU</th>
              <th scope="col" class="text-end">Memory</th>
              <th scope="col" class="text-end">Uptime</th>
              <th scope="col" class="text-end">Next restart</th>
              <th scope="col"><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in servers" :key="s.id">
              <td class="rsm-cell-name">
                <router-link
                  :to="{ name: 'instance-detail', params: { id: s.id } }"
                  class="fw-semibold text-decoration-none"
                >{{ s.name }}</router-link>
                <div class="small text-secondary">
                  <span :class="{ 'text-warning': s.template_id == null }">{{ scenarioOf(s) }}</span> · {{ branchLabel(s.branch) }}
                  <StageBadge :stage="s.template_stage" :version="s.template_prod_version" class="ms-1" />
                </div>
                <div
                  v-if="modsDownload(s.mods_download).text"
                  class="small text-secondary"
                  :title="modsDownload(s.mods_download).title"
                >{{ modsDownload(s.mods_download).text }}</div>
              </td>
              <td data-label="Status">
                <span class="d-inline-flex align-items-center gap-2 text-nowrap" :title="rowStatus(s).long">
                  <span class="rsm-dot" :class="dotClass(s)" aria-hidden="true"></span>
                  {{ rowStatus(s).label }}
                </span>
              </td>
              <td data-label="Players">
                <div class="rsm-num">{{ playersText(s) }}</div>
                <div class="progress rsm-players-bar" role="presentation">
                  <div class="progress-bar" :style="{ width: `${playersFill(s)}%` }"></div>
                </div>
              </td>
              <td data-label="FPS" class="text-end rsm-num">{{ fmtFps(s) }}</td>
              <td data-label="CPU" class="text-end rsm-num">{{ fmtCpu(s) }}</td>
              <td data-label="Memory" class="text-end rsm-num">{{ isRunning(s) ? fmtMem(s.mem_bytes) : '—' }}</td>
              <td data-label="Uptime" class="text-end rsm-num">{{ fmtUp(s) }}</td>
              <td
                data-label="Next restart"
                class="text-end rsm-num"
                :title="s.next_restart ? `${s.next_restart} (server time)` : ''"
              >{{ fmtNext(s) }}</td>
              <td class="rsm-cell-actions text-end text-nowrap">
                <template v-if="isRunning(s)">
                  <button
                    class="btn btn-sm btn-outline-secondary"
                    :disabled="!!pending[s.id]"
                    @click="action(s, 'stop')"
                  >Stop</button>
                  <button
                    class="btn btn-sm btn-outline-secondary ms-1"
                    :disabled="!!pending[s.id]"
                    @click="action(s, 'restart')"
                  >Restart</button>
                </template>
                <button
                  v-else
                  class="btn btn-sm btn-success"
                  :disabled="!s.server_files_ready || s.template_id == null || !!pending[s.id]"
                  :title="s.template_id == null ? 'Choose a template in its Settings first'
                    : s.server_files_ready ? '' : `${branchLabel(s.branch)} server files are not downloaded yet`"
                  @click="action(s, 'start')"
                >Start</button>
                <button
                  class="btn btn-sm btn-outline-danger ms-1"
                  :aria-label="`Delete ${s.name}`"
                  @click="deleting = s"
                >Delete</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <p v-else-if="!loadError" class="text-secondary">Loading…</p>

    <!-- Restart all: every player on the host is disconnected, so confirm it -->
    <div v-if="restartAll.open" class="modal d-block" tabindex="-1" style="background: rgba(0,0,0,.5)">
      <div class="modal-dialog">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title">
              Restart {{ running.length }} running server{{ running.length === 1 ? '' : 's' }}?
            </h5>
            <button type="button" class="btn-close" @click="restartAll.open = false"></button>
          </div>
          <div class="modal-body">
            <p class="mb-2">{{ running.map((s) => s.name).join(', ') }}</p>
            <p class="small text-secondary mb-0">
              Everyone playing on them is disconnected, and each server takes a few minutes to
              load its mods and world again.
            </p>
          </div>
          <div class="modal-footer">
            <button class="btn btn-outline-secondary" @click="restartAll.open = false">Cancel</button>
            <button class="btn btn-warning" :disabled="restartAll.busy" @click="confirmRestartAll">
              {{ restartAll.busy ? 'Restarting…' : 'Restart all' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- Create modal -->
    <div v-if="showCreate" class="modal d-block" tabindex="-1" style="background: rgba(0,0,0,.5)">
      <div class="modal-dialog">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title">New server</h5>
            <button type="button" class="btn-close" @click="showCreate = false"></button>
          </div>
          <div class="modal-body">
            <div v-if="create.error" class="alert alert-danger py-2 small">{{ create.error }}</div>
            <div v-if="!hasTemplates" class="alert alert-info py-2 small">
              You need a <router-link :to="{ name: 'templates' }">template</router-link> first.
            </div>
            <template v-else>
              <div class="mb-3">
                <label class="form-label">Server name</label>
                <input
                  v-model="create.name"
                  class="form-control"
                  placeholder="e.g. conflict-1"
                  autocomplete="off"
                  autocorrect="off"
                  spellcheck="false"
                />
              </div>
              <div class="mb-3">
                <label class="form-label">Template</label>
                <select
                  v-model="create.template_id"
                  class="form-select"
                  @change="create.template_version = null"
                >
                  <optgroup v-for="g in groupByStage(templates)" :key="g.stage" :label="g.label">
                    <option v-for="t in g.items" :key="t.id" :value="t.id">{{ t.name }}</option>
                  </optgroup>
                </select>
                <select
                  v-if="createVersions.length"
                  v-model="create.template_version"
                  class="form-select mt-2"
                  aria-label="Template version"
                >
                  <option v-for="o in createVersions" :key="String(o.value)" :value="o.value">
                    {{ o.label }}
                  </option>
                </select>
              </div>
              <div class="mb-3">
                <label class="form-label">Game version</label>
                <select v-model="create.branch" class="form-select">
                  <option value="stable">Stable (1874900)</option>
                  <option value="experimental">Experimental (1890870)</option>
                </select>
              </div>
              <div class="form-check mb-2">
                <input id="customPorts" v-model="create.customPorts" class="form-check-input" type="checkbox" />
                <label for="customPorts" class="form-check-label">
                  Set network ports manually
                  <small class="text-secondary d-block">Otherwise assigned automatically from the configured ranges</small>
                </label>
              </div>
              <div v-if="create.customPorts" class="row g-2">
                <div class="col-4">
                  <label class="form-label small">Game (UDP)</label>
                  <input v-model.number="create.game_port" type="number" class="form-control" placeholder="2001" />
                </div>
                <div class="col-4">
                  <label class="form-label small">A2S (UDP)</label>
                  <input v-model.number="create.a2s_port" type="number" class="form-control" placeholder="17777" />
                </div>
                <div class="col-4">
                  <label class="form-label small">RCON (UDP)</label>
                  <input v-model.number="create.rcon_port" type="number" class="form-control" placeholder="19999" />
                </div>
              </div>
              <div v-if="create.needsKey" class="mt-3">
                <label for="createHosterKey" class="form-label">Hoster key</label>
                <input
                  id="createHosterKey" v-model="create.key" type="password" class="form-control"
                  autocomplete="new-password"
                />
                <div class="form-text">Adding a server on this host needs the host's key.</div>
              </div>
            </template>
          </div>
          <div class="modal-footer">
            <button class="btn btn-outline-secondary" @click="showCreate = false">Cancel</button>
            <button
              class="btn btn-primary"
              :disabled="!hasTemplates || create.busy || !create.name.trim() || (create.needsKey && !create.key)"
              @click="submitCreate"
            >
              {{ create.busy ? 'Creating…' : 'Create' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <DeleteServerDialog
      v-if="deleting"
      :server="deleting"
      @close="deleting = null"
      @deleted="onDeleted"
    />
    <CleanStartDialog
      v-if="cleanStart"
      :server="cleanStart"
      @close="cleanStart = null"
      @started="cleanStarted"
    />
  </div>
</template>

<style scoped>
.rsm-players-bar {
  height: 0.25rem;
  width: 5.5rem;
  margin-top: 0.25rem;
}

.rsm-fleet thead th {
  font-weight: 500;
  color: var(--bs-secondary-color);
  white-space: nowrap;
}

.rsm-fleet tbody tr:last-child td {
  border-bottom: 0;
}

/* On a phone the table becomes one stacked block per server: name on top, the
   figures as labelled pairs, the buttons at the bottom. */
@media (max-width: 767.98px) {
  .rsm-fleet thead {
    display: none;
  }

  .rsm-fleet tbody tr {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.35rem 1rem;
    padding: 0.75rem 1rem;
    border-bottom: 1px solid var(--bs-border-color);
  }

  .rsm-fleet tbody tr:last-child {
    border-bottom: 0;
  }

  .rsm-fleet tbody td {
    display: block;
    padding: 0;
    border: 0;
    text-align: left !important;
  }

  .rsm-fleet td[data-label]::before {
    content: attr(data-label);
    display: block;
    font-size: 0.75rem;
    color: var(--bs-secondary-color);
  }

  .rsm-fleet .rsm-cell-name,
  .rsm-fleet .rsm-cell-actions {
    grid-column: 1 / -1;
  }

  .rsm-fleet .rsm-cell-actions {
    margin-top: 0.25rem;
  }
}
</style>
