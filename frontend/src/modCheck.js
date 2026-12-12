// The mod check (#270): the test boot's answer, mods held back, and what the
// check did after a restart. Kept free of Vue so it can be tested alone.

export const PHASE_LABELS = {
  preparing: 'Preparing…',
  starting: 'Starting the test server…',
  loading: 'Loading the mods…',
}

export const EVENT_LABELS = {
  held: 'Held back',
  newer: 'Newer mods',
  recovered: 'Recovered',
  failed: 'Failed',
  released: 'Released',
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

// One line for a finished test boot; a failed one gets the red box instead.
export function testBootSummary(result) {
  if (!result) return ''
  switch (result.result) {
    case 'passed':
      return (
        `Came online in ${result.seconds ?? '?'} s with ${plural(result.mod_count || 0, 'mod')} ` +
        `as they are on disk${result.build ? ` (game build ${result.build})` : ''}.`
      )
    case 'failed':
      return 'The test server did not start.'
    case 'not_ready':
      return (
        `Not tested: ${plural(result.missing?.length || 0, 'mod')} ` +
        `${(result.missing?.length || 0) === 1 ? 'is' : 'are'} not on this server's disk at ` +
        'the version it would run. Start the server once so it downloads them, then test again.'
      )
    case 'stalled':
      return (
        'The test server stopped writing its log before it came online: it hangs. ' +
        'A broken or half-downloaded mod file does this; Redownload and bake fetches the mods afresh.'
      )
    case 'stopped':
      return 'The test server stopped before it came online, and its log names no error.'
    case 'timeout':
      return 'The test server gave no answer in 15 minutes and was removed.'
    case 'cancelled':
      return 'Cancelled.'
    default:
      return result.error || 'The test boot could not run.'
  }
}

// The test boot's answer shaped like a failed start, for the red box.
export function asFailure(result) {
  if (result?.result !== 'failed') return null
  return {
    failed: true,
    mods: Array.isArray(result.mods) ? result.mods : [],
    script_errors: result.script_errors || [],
    compile_errors: result.compile_errors || [],
    fatal: result.fatal || [],
    template_id: null,
  }
}

export function missingText(m) {
  if (m.dependency) return `${m.name}: needed by a mod, not downloaded`
  if (m.on_disk) return `${m.name}: ${m.version} wanted, ${m.on_disk} on disk`
  return `${m.name}: not downloaded`
}

export function holdText(h) {
  return `${h.name}: kept at ${h.version}, because ${h.bad} stopped the server`
}
