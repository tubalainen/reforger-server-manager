// Pure helpers for the player history (who joined which server, from where, for
// how long). Kept free of Vue so they can be tested on their own.

// Seconds as "2h 5m", "3d 4h", "45s"; '—' when unknown.
export function formatDuration(seconds) {
  if (seconds == null) return '—'
  if (seconds < 60) return `${seconds}s`
  const d = Math.floor(seconds / 86400)
  const h = Math.floor((seconds % 86400) / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (d) return `${d}d ${h}h`
  if (h) return `${h}h ${m}m`
  return `${m}m`
}

// An ISO time in the viewer's locale; '' when absent.
export function formatWhen(iso) {
  return iso ? new Date(iso).toLocaleString() : ''
}

// How a session ended, in words. The server's own reason codes are not
// documented by Bohemia, so they are shown as they are.
export function endText(s) {
  if (s.online) return 'Still on'
  if (s.end_reason === 'left') {
    return s.reason_code != null ? `Left (reason ${s.reason_code})` : 'Left'
  }
  if (s.end_reason === 'server_stopped') return 'Server stopped'
  if (s.end_reason === 'replaced') return 'Rejoined'
  return '—'
}

export const EVENT_LABELS = {
  faction: 'Faction',
  editor: 'Game Master',
  kick: 'Kick',
  ban: 'Ban',
}

export function steamUrl(steamId) {
  return steamId ? `https://steamcommunity.com/profiles/${steamId}` : null
}

// The query string for the history API from the page's filters; empty values
// are left out. `since`/`until` are yyyy-mm-dd from a date input, sent as the
// start of that day in the viewer's time zone (until: the day after, exclusive).
export function historyQuery({ instanceId, q, playerKey, since, until, online, limit, offset } = {}) {
  const params = new URLSearchParams()
  if (instanceId != null && instanceId !== '') params.set('instance_id', String(instanceId))
  if (q && q.trim()) params.set('q', q.trim())
  if (playerKey) params.set('player_key', playerKey)
  if (online != null) params.set('online', online ? 'true' : 'false')
  if (since) params.set('since', new Date(`${since}T00:00:00`).toISOString())
  if (until) {
    const end = new Date(`${until}T00:00:00`)
    end.setDate(end.getDate() + 1)
    params.set('until', end.toISOString())
  }
  if (limit != null) params.set('limit', String(limit))
  if (offset) params.set('offset', String(offset))
  const text = params.toString()
  return text ? `?${text}` : ''
}
