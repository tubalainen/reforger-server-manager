<script setup>
// Who is on now, and the player history: who joined, from where, with which ids,
// for how long. Read by the manager from each run's console log. Used on the
// Players page (every server of this team) and on a server's own Players tab
// (that server only; its live list above is the "now" there). Everyone may read
// it; deleting asks for the hoster key when one is set.
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { hosterKeyHeaders, hosterKeyRequired } from '../hosterKey'
import {
  endText, EVENT_LABELS, formatDuration, formatWhen, historyQuery, steamUrl,
} from '../playerHistory'

const props = defineProps({
  // One server's history; null = every server (then `servers` fills the filter).
  instanceId: { type: Number, default: null },
  servers: { type: Array, default: () => [] },
  // Offer "Online now"; off where a live list already shows it.
  showNow: { type: Boolean, default: true },
})

const PAGE = 100
// now = who is on at this moment, one row each with the server they are on;
// sessions = the history, one row per visit (who, where, when, how long);
// players = the same history summed up per player.
const view = ref(props.showNow ? 'now' : 'sessions')
const historyView = ref('sessions')
const mode = computed(() => (view.value === 'now' ? 'now' : 'history'))
function setMode(m) {
  view.value = m === 'now' ? 'now' : historyView.value
}
function setHistoryView(v) {
  historyView.value = v
  view.value = v
}
const filters = reactive({ q: '', server: '', since: '', until: '' })
const status = ref(null)
const rows = ref([])
const total = ref(0)
const offset = ref(0)
const loading = ref(false)
const error = ref('')

// Addresses are hidden until asked for (shared with the live list), so the page
// can be screenshotted without painting over them.
const IP_KEY = 'rsm.players.showIp'
const showIp = ref(false)
try {
  showIp.value = localStorage.getItem(IP_KEY) === '1'
} catch {
  /* storage blocked */
}
watch(showIp, (on) => {
  try {
    localStorage.setItem(IP_KEY, on ? '1' : '0')
  } catch {
    /* storage blocked */
  }
})

const scope = computed(() => ({
  instanceId: props.instanceId ?? (filters.server === '' ? null : filters.server),
  q: filters.q,
  since: filters.since,
  until: filters.until,
}))

// Only the newest request may fill the table: a slow answer for the view or
// filters just left must not land in the other view's table.
let latest = 0
async function load() {
  const ticket = ++latest
  loading.value = true
  error.value = ''
  try {
    let next
    let count
    if (view.value === 'now') {
      const res = await api(`/api/players/sessions${historyQuery({
        instanceId: scope.value.instanceId, q: scope.value.q, online: true, limit: 500,
      })}`)
      next = res.sessions
      count = res.total
    } else if (view.value === 'players') {
      next = await api(`/api/players/players${historyQuery(scope.value)}`)
      count = next.length
    } else {
      const res = await api(
        `/api/players/sessions${historyQuery({ ...scope.value, limit: PAGE, offset: offset.value })}`,
      )
      next = res.sessions
      count = res.total
    }
    if (ticket !== latest) return
    rows.value = next
    total.value = count
  } catch (e) {
    if (ticket === latest) error.value = e.message
  } finally {
    if (ticket === latest) loading.value = false
  }
}

let typing = null
watch(() => filters.q, () => {
  clearTimeout(typing)
  typing = setTimeout(() => { offset.value = 0; load() }, 300)
})
watch(() => [filters.server, filters.since, filters.until], () => {
  offset.value = 0
  load()
})
// Players and sessions are different rows: never draw one with the other's table.
watch(view, () => {
  rows.value = []
  total.value = 0
  offset.value = 0
  load()
})
watch(offset, load)

// "Online now" follows the servers: the history reads their logs every 15 s.
let refresh = null
// Esc closes the open dialog, the top one first.
function onKey(e) {
  if (e.key !== 'Escape') return
  if (del.what) del.what = null
  else if (detail.value || detailError.value) {
    detail.value = null
    detailError.value = ''
  }
}
onMounted(async () => {
  window.addEventListener('keydown', onKey)
  refresh = setInterval(() => {
    if (view.value === 'now' && !document.hidden) load()
  }, 15000)
  try {
    status.value = await api('/api/players/status')
  } catch {
    status.value = null
  }
  load()
})
onUnmounted(() => {
  clearInterval(refresh)
  window.removeEventListener('keydown', onKey)
})

const nowServers = computed(() =>
  view.value === 'now' ? new Set(rows.value.map((s) => s.instance_id)).size : 0,
)

const csvHref = computed(() => `/api/players/export.csv${historyQuery(scope.value)}`)

// One player's page
const detail = ref(null)
const detailError = ref('')
async function openPlayer(key) {
  detailError.value = ''
  try {
    detail.value = await api(`/api/players/player?key=${encodeURIComponent(key)}`)
  } catch (e) {
    detailError.value = e.message
  }
}
const eventsBySession = computed(() => {
  const map = {}
  for (const e of detail.value?.events || []) (map[e.session_id] ||= []).push(e)
  return map
})

// Deleting: all of it (or this server's), or one player
const del = reactive({ what: null, needsKey: false, key: '', busy: false, error: '' })
function askDelete(what) {
  Object.assign(del, { what, key: '', busy: false, error: '' })
  hosterKeyRequired().then((yes) => { del.needsKey = yes })
}
async function confirmDelete() {
  del.busy = true
  del.error = ''
  try {
    const headers = hosterKeyHeaders(del.key)
    if (del.what === 'player') {
      await api(`/api/players/player?key=${encodeURIComponent(detail.value.player_key)}`, {
        method: 'DELETE', headers,
      })
      detail.value = null
    } else {
      const q = props.instanceId != null ? `?instance_id=${props.instanceId}` : ''
      await api(`/api/players/history${q}`, { method: 'DELETE', headers })
    }
    del.what = null
    load()
  } catch (e) {
    del.error = e.message
  } finally {
    del.busy = false
  }
}

const copied = ref('')
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    copied.value = text
    setTimeout(() => { if (copied.value === text) copied.value = '' }, 2000)
  } catch {
    /* clipboard blocked: the id is selectable anyway */
  }
}
</script>

<template>
  <div class="card">
    <div class="card-header py-2 d-flex align-items-center gap-2 flex-wrap">
      <div v-if="showNow" class="btn-group" role="group" aria-label="Show">
        <button type="button" class="btn btn-sm" :class="mode === 'now' ? 'btn-primary' : 'btn-outline-primary'" :aria-pressed="mode === 'now'" @click="setMode('now')">Online now</button>
        <button type="button" class="btn btn-sm" :class="mode === 'history' ? 'btn-primary' : 'btn-outline-primary'" :aria-pressed="mode === 'history'" @click="setMode('history')">History</button>
      </div>
      <span v-else class="fw-semibold small me-2">Player history</span>
      <div v-if="mode === 'history'" class="btn-group btn-group-sm ms-1" role="group" aria-label="Rows">
        <button type="button" class="btn" :class="view === 'sessions' ? 'btn-secondary' : 'btn-outline-secondary'" @click="setHistoryView('sessions')">Each session</button>
        <button type="button" class="btn" :class="view === 'players' ? 'btn-secondary' : 'btn-outline-secondary'" @click="setHistoryView('players')">Per player</button>
      </div>
      <span v-if="mode === 'now' && !loading" class="small text-secondary ms-1">
        {{ total }} online{{ instanceId == null ? ` on ${nowServers} server${nowServers === 1 ? '' : 's'}` : '' }}
      </span>
      <div class="form-check form-switch small mb-0 ms-auto">
        <input :id="`rsm-hist-ip-${instanceId ?? 'all'}`" v-model="showIp" class="form-check-input" type="checkbox" />
        <label class="form-check-label" :for="`rsm-hist-ip-${instanceId ?? 'all'}`">Show IP addresses</label>
      </div>
    </div>

    <div class="card-body py-2 d-flex flex-wrap gap-2 align-items-end border-bottom">
      <div class="rsm-grow">
        <label class="form-label small mb-0" :for="`rsm-hist-q-${instanceId ?? 'all'}`">Search</label>
        <input
          :id="`rsm-hist-q-${instanceId ?? 'all'}`"
          v-model="filters.q"
          type="search"
          class="form-control form-control-sm"
          placeholder="Name, IP, Steam or identity id"
          maxlength="100"
        />
      </div>
      <div v-if="instanceId == null">
        <label class="form-label small mb-0" for="rsm-hist-server">Server</label>
        <select id="rsm-hist-server" v-model="filters.server" class="form-select form-select-sm">
          <option value="">All servers</option>
          <option v-for="s in servers" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select>
      </div>
      <template v-if="mode === 'history'">
      <div>
        <label class="form-label small mb-0" :for="`rsm-hist-from-${instanceId ?? 'all'}`">From</label>
        <input :id="`rsm-hist-from-${instanceId ?? 'all'}`" v-model="filters.since" type="date" class="form-control form-control-sm" />
      </div>
      <div>
        <label class="form-label small mb-0" :for="`rsm-hist-to-${instanceId ?? 'all'}`">To</label>
        <input :id="`rsm-hist-to-${instanceId ?? 'all'}`" v-model="filters.until" type="date" class="form-control form-control-sm" />
      </div>
      <a class="btn btn-sm btn-outline-secondary" :href="csvHref" download>Download CSV</a>
      <button type="button" class="btn btn-sm btn-outline-danger" @click="askDelete('all')">
        {{ instanceId != null ? 'Delete this server’s history…' : 'Delete history…' }}
      </button>
      </template>
    </div>

    <div v-if="status && !status.enabled" class="alert alert-warning rounded-0 mb-0 py-2 small">
      The player history is off (PLAYER_HISTORY_DAYS=0 in the host's .env file).
      What is listed below was kept from before.
    </div>
    <div v-if="error" class="alert alert-danger rounded-0 mb-0 py-2 small">{{ error }}</div>

    <div v-if="loading && !rows.length" class="card-body"><p class="text-secondary mb-0">Loading…</p></div>
    <div v-else-if="!rows.length" class="card-body">
      <p class="text-secondary fst-italic mb-0">
        <template v-if="mode === 'now'">{{ filters.q || filters.server !== '' ? 'Nothing matches.' : 'No one is on right now.' }}</template>
        <template v-else>{{ filters.q || filters.since || filters.until || filters.server !== '' ? 'Nothing matches.' : 'No one has joined yet.' }}</template>
      </p>
    </div>

    <!-- Who is on now: one row each, with the server they are on -->
    <div v-else-if="view === 'now'" class="table-responsive">
      <table class="table table-sm table-hover mb-0 small rsm-hist">
        <thead class="text-nowrap">
          <tr>
            <th scope="col">Name</th>
            <th v-if="instanceId == null" scope="col">On server</th>
            <th scope="col">Joined</th>
            <th scope="col">Online for</th>
            <th scope="col">Faction</th>
            <th scope="col">Platform</th>
            <th scope="col">IP address</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in rows" :key="s.id" class="rsm-click" @click="openPlayer(s.player_key)">
            <td class="fw-semibold rsm-name">
              <button type="button" class="btn btn-link btn-sm p-0 fw-semibold text-start" @click.stop="openPlayer(s.player_key)">{{ s.name || '(no name)' }}</button>
            </td>
            <td v-if="instanceId == null">{{ s.server_name }}</td>
            <td class="text-nowrap">{{ formatWhen(s.connected_at) }}</td>
            <td class="text-nowrap">{{ formatDuration(s.seconds) }}</td>
            <td>{{ s.faction || '—' }}</td>
            <td>{{ s.platform || '—' }}</td>
            <td class="font-monospace text-nowrap">
              <template v-if="!s.ip">—</template>
              <template v-else-if="showIp">{{ s.ip }}</template>
              <span v-else class="text-secondary">hidden</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- The history summed up per player -->
    <div v-else-if="view === 'players'" class="table-responsive">
      <table class="table table-sm table-hover mb-0 small rsm-hist">
        <thead class="text-nowrap">
          <tr>
            <th scope="col">Name</th>
            <th scope="col">Last seen</th>
            <th scope="col">Sessions</th>
            <th scope="col">Time played</th>
            <th v-if="instanceId == null" scope="col">Played on</th>
            <th scope="col">Platform</th>
            <th scope="col">IPs</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="p in rows" :key="p.player_key" class="rsm-click" @click="openPlayer(p.player_key)">
            <td class="fw-semibold rsm-name">
              <button type="button" class="btn btn-link btn-sm p-0 fw-semibold text-start" @click.stop="openPlayer(p.player_key)">{{ p.name || '(no name)' }}</button>
              <div v-if="p.names.length > 1" class="text-secondary fw-normal">
                also {{ p.names.filter((n) => n !== p.name).join(', ') }}
              </div>
            </td>
            <td class="text-nowrap">
              <span v-if="p.online" class="text-success">Online now on {{ p.online_on.join(', ') }}</span>
              <template v-else>{{ formatWhen(p.last_seen) }}</template>
            </td>
            <td>{{ p.sessions }}</td>
            <td class="text-nowrap">{{ formatDuration(p.seconds) }}</td>
            <td v-if="instanceId == null">{{ p.servers.join(', ') }}</td>
            <td>{{ p.platform || '—' }}</td>
            <td>{{ p.ips }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- The history: one row per session (who, where, when, how long) -->
    <div v-else class="table-responsive">
      <table class="table table-sm table-hover mb-0 small rsm-hist">
        <thead class="text-nowrap">
          <tr>
            <th scope="col">Name</th>
            <th v-if="instanceId == null" scope="col">Server</th>
            <th scope="col">Joined</th>
            <th scope="col">Left</th>
            <th scope="col">Played</th>
            <th scope="col">How it ended</th>
            <th scope="col">Faction</th>
            <th scope="col">Platform</th>
            <th scope="col">IP address</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in rows" :key="s.id" class="rsm-click" @click="openPlayer(s.player_key)">
            <td class="fw-semibold rsm-name">
              <button type="button" class="btn btn-link btn-sm p-0 fw-semibold text-start" @click.stop="openPlayer(s.player_key)">{{ s.name || '(no name)' }}</button>
            </td>
            <td v-if="instanceId == null">{{ s.server_name }}</td>
            <td class="text-nowrap">{{ formatWhen(s.connected_at) }}</td>
            <td class="text-nowrap">
              <span v-if="s.online" class="text-success">Still on</span>
              <template v-else>{{ formatWhen(s.disconnected_at) || '—' }}</template>
            </td>
            <td class="text-nowrap">{{ formatDuration(s.seconds) }}</td>
            <td class="text-nowrap">{{ s.online ? '—' : endText(s) }}</td>
            <td>{{ s.faction || '—' }}</td>
            <td>{{ s.platform || '—' }}</td>
            <td class="font-monospace text-nowrap">
              <template v-if="!s.ip">—</template>
              <template v-else-if="showIp">{{ s.ip }}</template>
              <span v-else class="text-secondary">hidden</span>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-if="total > PAGE" class="card-footer small d-flex align-items-center gap-2">
        <button type="button" class="btn btn-sm btn-link p-0" :disabled="offset === 0" @click="offset = Math.max(0, offset - PAGE)">← Newer</button>
        <span class="text-secondary">{{ offset + 1 }}–{{ Math.min(offset + PAGE, total) }} of {{ total }}</span>
        <button type="button" class="btn btn-sm btn-link p-0" :disabled="offset + PAGE >= total" @click="offset += PAGE">Older →</button>
      </div>
    </div>

    <div class="card-footer small text-secondary">
      Read from the servers' console logs<template v-if="status && status.enabled">, kept {{ status.days }} days</template>.
      Kicks and bans made here are noted on the player's session.
    </div>

    <!-- One player -->
    <div v-if="detail || detailError" class="modal d-block" tabindex="-1" style="background: rgba(0,0,0,.5)" @click.self="detail = null; detailError = ''">
      <div class="modal-dialog modal-xl modal-dialog-scrollable">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title">
              {{ detail ? detail.name || '(no name)' : 'Player' }}
              <span v-if="detail && detail.online" class="badge text-bg-success ms-1 align-middle">Online</span>
            </h5>
            <button type="button" class="btn-close" aria-label="Close" @click="detail = null; detailError = ''"></button>
          </div>
          <div class="modal-body small">
            <p v-if="detailError" class="text-danger">{{ detailError }}</p>
            <template v-if="detail">
              <div class="row g-3 mb-3">
                <div class="col-md-6">
                  <h6>Identifiers</h6>
                  <dl class="rsm-dl mb-0">
                    <template v-if="detail.identity_id">
                      <dt>Identity</dt>
                      <dd>
                        <span class="font-monospace">{{ detail.identity_id }}</span>
                        <button type="button" class="btn btn-link btn-sm p-0 ms-1 align-baseline" title="Copy — paste it into a template's whitelist, ban list or admins" @click="copy(detail.identity_id)">{{ copied === detail.identity_id ? 'Copied' : 'Copy' }}</button>
                      </dd>
                    </template>
                    <template v-if="detail.steam_id">
                      <dt>Steam</dt>
                      <dd><a class="font-monospace" :href="steamUrl(detail.steam_id)" target="_blank" rel="noopener noreferrer">{{ detail.steam_id }}</a></dd>
                    </template>
                    <template v-if="detail.be_guid">
                      <dt>BattlEye</dt>
                      <dd class="font-monospace text-secondary">{{ detail.be_guid }}</dd>
                    </template>
                    <dt>Platform</dt>
                    <dd>{{ detail.platform || '—' }}</dd>
                    <dt>Time played</dt>
                    <dd>{{ formatDuration(detail.seconds) }} in {{ detail.sessions.length }} session{{ detail.sessions.length === 1 ? '' : 's' }}</dd>
                  </dl>
                </div>
                <div class="col-md-6">
                  <h6>Names</h6>
                  <p class="mb-2">
                    <span v-for="(n, i) in detail.names" :key="n.value">{{ i ? ', ' : '' }}{{ n.value }} <span class="text-secondary">({{ n.sessions }})</span></span>
                  </p>
                  <h6>Servers</h6>
                  <p class="mb-2">
                    <span v-for="(s, i) in detail.servers" :key="s.instance_id">{{ i ? ', ' : '' }}{{ s.server_name }} <span class="text-secondary">({{ formatDuration(s.seconds) }})</span></span>
                  </p>
                  <template v-if="detail.factions.length">
                    <h6>Factions</h6>
                    <p class="mb-2">
                      <span v-for="(f, i) in detail.factions" :key="f.value">{{ i ? ', ' : '' }}{{ f.value }} <span class="text-secondary">({{ f.sessions }})</span></span>
                    </p>
                  </template>
                  <h6>IP addresses</h6>
                  <p v-if="!showIp" class="text-secondary mb-0">{{ detail.ips.length }} — turn on “Show IP addresses” to see them</p>
                  <ul v-else class="list-unstyled mb-0">
                    <li v-for="ip in detail.ips" :key="ip.value">
                      <span class="font-monospace">{{ ip.value }}</span>
                      <span class="text-secondary"> — {{ ip.sessions }} session{{ ip.sessions === 1 ? '' : 's' }}, last {{ formatWhen(ip.last) }}</span>
                    </li>
                  </ul>
                </div>
              </div>

              <h6>Sessions</h6>
              <div class="table-responsive">
                <table class="table table-sm mb-0 rsm-hist">
                  <thead class="text-nowrap">
                    <tr>
                      <th scope="col">Joined</th>
                      <th scope="col">Server</th>
                      <th scope="col">Played</th>
                      <th scope="col">Ended</th>
                      <th scope="col">As</th>
                      <th scope="col">IP address</th>
                      <th scope="col">What happened</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="s in detail.sessions" :key="s.id">
                      <td class="text-nowrap">{{ formatWhen(s.connected_at) }}</td>
                      <td>{{ s.server_name }}</td>
                      <td class="text-nowrap">{{ formatDuration(s.seconds) }}</td>
                      <td class="text-nowrap" :title="formatWhen(s.disconnected_at)">{{ endText(s) }}</td>
                      <td>{{ s.name }}<span v-if="s.faction" class="text-secondary"> · {{ s.faction }}</span></td>
                      <td class="font-monospace text-nowrap">
                        <template v-if="!s.ip">—</template>
                        <template v-else-if="showIp">{{ s.ip }}</template>
                        <span v-else class="text-secondary">hidden</span>
                      </td>
                      <td>
                        <details v-if="(eventsBySession[s.id] || []).length">
                          <summary>{{ eventsBySession[s.id].length }} event{{ eventsBySession[s.id].length === 1 ? '' : 's' }}</summary>
                          <ul class="list-unstyled mb-0 mt-1">
                            <li v-for="(e, i) in eventsBySession[s.id]" :key="i">
                              <span class="text-secondary">{{ e.at ? new Date(e.at).toLocaleTimeString() : '' }}</span>
                              <span class="badge text-bg-light border ms-1">{{ EVENT_LABELS[e.kind] || e.kind }}</span>
                              {{ e.detail }}
                            </li>
                          </ul>
                        </details>
                        <span v-else class="text-secondary">—</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
          </div>
          <div v-if="detail" class="modal-footer">
            <a class="btn btn-outline-secondary btn-sm me-auto" :href="`/api/players/export.csv${historyQuery({ playerKey: detail.player_key })}`" download>Download CSV</a>
            <button type="button" class="btn btn-outline-danger btn-sm" @click="askDelete('player')">Forget this player…</button>
            <button type="button" class="btn btn-secondary btn-sm" @click="detail = null">Close</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Delete -->
    <div v-if="del.what" class="modal d-block" tabindex="-1" style="background: rgba(0,0,0,.5)">
      <div class="modal-dialog">
        <form class="modal-content" @submit.prevent="confirmDelete">
          <div class="modal-header">
            <h5 class="modal-title">
              <template v-if="del.what === 'player'">Forget {{ detail?.name || 'this player' }}?</template>
              <template v-else-if="instanceId != null">Delete this server's player history?</template>
              <template v-else>Delete the whole player history?</template>
            </h5>
            <button type="button" class="btn-close" aria-label="Close" @click="del.what = null"></button>
          </div>
          <div class="modal-body">
            <p v-if="del.what === 'player'">
              Every session, name, address and id kept about this player is deleted, on every server.
            </p>
            <p v-else>
              Every session kept{{ instanceId != null ? ' for this server' : '' }} is deleted. The logs
              already read are not read again.
            </p>
            <p class="text-secondary small">
              This cannot be undone. Anyone on a server right now comes back with the session they are in.
            </p>
            <template v-if="del.needsKey">
              <label for="rsm-hist-key" class="form-label">Hoster key</label>
              <input id="rsm-hist-key" v-model="del.key" type="password" class="form-control" autocomplete="off" />
              <p class="form-text mb-0">HOSTER_KEY in the host's .env file.</p>
            </template>
            <p v-if="del.error" class="text-danger small mt-2 mb-0">{{ del.error }}</p>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline-secondary" @click="del.what = null">Cancel</button>
            <button type="submit" class="btn btn-danger" :disabled="del.busy || (del.needsKey && !del.key)">Delete</button>
          </div>
        </form>
      </div>
    </div>
  </div>
</template>

<style scoped>
.rsm-hist th,
.rsm-hist td {
  padding: 0.45rem 0.5rem;
  vertical-align: top;
}

.rsm-hist .rsm-name {
  overflow-wrap: break-word;
  min-width: 8rem;
}

.rsm-click {
  cursor: pointer;
}

.rsm-grow {
  flex: 1 1 14rem;
}

.rsm-dl {
  display: grid;
  grid-template-columns: auto 1fr;
  column-gap: 1rem;
}

.rsm-dl dt {
  font-weight: normal;
  color: var(--bs-secondary-color);
}

.rsm-dl dd {
  margin-bottom: 0.25rem;
  word-break: break-all;
}
</style>
