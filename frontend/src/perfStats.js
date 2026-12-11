// Turns the parsed -logStats "nerd stats" line (stats.perf, #126) into labelled
// rows with plain-English tooltips, grouped for the panel on the server Overview.
//
// Field meanings are taken from the official wiki where it documents them
// (Arma Reforger: Startup Parameters → "logStats", v1.3.0): FPS, frame time
// (avg/min/max), Mem (an in-engine approximation), Player, AI, the parenthesised
// Veh value = vehicles spawned, and Proj = active shells/missiles/grenades with
// the total after the bar. Newer server builds print fields the 1.3 docs don't
// cover — AIChar, mean/median frame times, a Streaming(…) block, and per-client
// [C#] PktLoss/Rtt — which we label from the engine's own output and mark as not
// documented, rather than guess their exact meaning.
import { formatBytes } from './format'

const UNDOCUMENTED = " (the server's own figure; not in Bohemia's documentation)"

function row(label, value, title) {
  return { label, value, title }
}

function frameTimeRow(ft) {
  if (!ft || ft.avg == null) return null
  let value = `${ft.avg} ms`
  if (ft.min != null && ft.max != null) value += ` (${ft.min}–${ft.max})`
  const extra = ['mean', 'median']
    .filter((k) => ft[k] != null)
    .map((k) => `${k} ${ft[k]} ms`)
    .join(', ')
  const title =
    'How long the server takes to compute one simulation frame, in ' +
    'milliseconds — lower is better. Shown as average (min–max)' +
    (extra ? `; also ${extra}.` : '.')
  return row('Frame time', value, title)
}

// Build [{ title, rows: [{ label, value, title }] }] for the scalar figures.
// Only fields the log line actually carried appear.
export function perfGroups(perf) {
  if (!perf) return []
  const performance = []
  if (perf.fps != null) {
    performance.push(row('Server FPS', perf.fps,
      'Server simulation frame rate. A healthy server holds near its configured ' +
      'maximum; sustained low FPS means the server is overloaded.'))
  }
  const ft = frameTimeRow(perf.frame_time_ms)
  if (ft) performance.push(ft)
  if (perf.mem_kb != null) {
    performance.push(row('Server memory', formatBytes(perf.mem_kb * 1024, { empty: '—' }),
      'Memory the server reports for its own use. It is the engine’s own ' +
      'approximation, so it will not exactly match the operating-system memory ' +
      'figure in the tiles above.'))
  }

  const world = []
  if (perf.players != null) {
    world.push(row('Players', perf.players, 'Players currently connected.'))
  }
  if (perf.ai != null) {
    world.push(row('AI', perf.ai, 'AI agents currently spawned on the server.'))
  }
  if (perf.ai_char != null) {
    world.push(row('AI characters', perf.ai_char,
      'AI character entities currently spawned.' + UNDOCUMENTED))
  }
  if (perf.veh) {
    const title =
      'Vehicles currently spawned.' +
      (perf.veh.other != null
        ? ` The server also reports ${perf.veh.other} as a second figure whose ` +
          'meaning is not documented.'
        : '')
    world.push(row('Vehicles', perf.veh.spawned, title))
  }
  if (perf.proj) {
    const p = perf.proj
    world.push(row('Projectiles', p.total,
      `Active projectiles in flight: ${p.shells} shells, ${p.missiles} missiles, ` +
      `${p.grenades} grenades (total ${p.total}).`))
  }
  if (perf.streaming) {
    const s = perf.streaming
    world.push(row('Streaming', `${s.dynamic} dynamic · ${s.static} static`,
      `The server's streaming counters, as it prints them: Dynam ${s.dynamic}, ` +
      `Static ${s.static}, Disabled ${s.disabled} | New ${s.new}, Del ${s.del}, ` +
      `Bump ${s.bump}.` + UNDOCUMENTED))
  }

  return [
    { title: 'Performance', rows: performance },
    { title: 'World', rows: world },
  ].filter((g) => g.rows.length)
}

// Per-connection network figures, one row per client, ordered by the engine's
// [C#] connection slot (the log prints them unsorted). The slot is not tied to a
// player name, and these figures are not in Bohemia's documentation.
export function perfClients(perf) {
  return [...((perf && perf.clients) || [])].sort((a, b) => a.id - b.id)
}
