import { describe, expect, it } from 'vitest'

import { perfClients, perfGroups } from '../perfStats'

const FULL = {
  at: '2026-07-19T19:13:00+00:00',
  fps: 59.9,
  frame_time_ms: { avg: 16.7, min: 3.0, max: 48.0, mean: 16.8, median: 16.8 },
  mem_kb: 2712416,
  players: 12,
  ai: 117,
  ai_char: 54,
  veh: { spawned: 15, other: 4 },
  proj: { shells: 0, missiles: 0, grenades: 0, total: 0 },
  streaming: { dynamic: 1244, static: 18706, disabled: 161, new: 0, del: 0, bump: 16 },
  clients: [
    { id: 0, pkt_loss: '0/100', rtt_ms: 14 },
    { id: 11, pkt_loss: '0/100', rtt_ms: 20 },
  ],
}

function flat(perf) {
  return Object.fromEntries(perfGroups(perf).flatMap((g) => g.rows).map((r) => [r.label, r]))
}

describe('perfGroups', () => {
  it('is empty when there is no perf data', () => {
    expect(perfGroups(null)).toEqual([])
    expect(perfGroups(undefined)).toEqual([])
  })

  it('labels every documented figure from the stats line', () => {
    const rows = flat(FULL)
    expect(rows['Server FPS'].value).toBe(59.9)
    expect(rows['Frame time'].value).toBe('16.7 ms (3–48)')
    expect(rows['Server memory'].value).toMatch(/GB|MB/) // 2712416 kB formatted
    expect(rows['Players'].value).toBe(12)
    expect(rows['AI'].value).toBe(117)
    expect(rows['AI characters'].value).toBe(54)
    // The parenthesised vehicle value is what the wiki documents (spawned).
    expect(rows['Vehicles'].value).toBe(15)
    expect(rows['Vehicles'].title).toContain('4') // the undocumented second figure is explained
    expect(rows['Projectiles'].value).toBe(0)
    expect(rows['Projectiles'].title).toContain('shells')
    expect(rows['Streaming'].value).toBe('1244 dynamic · 18706 static')
  })

  it('marks the undocumented fields honestly', () => {
    const rows = flat(FULL)
    expect(rows['AI characters'].title).toMatch(/not in Bohemia/i)
    expect(rows['Streaming'].title).toMatch(/not in Bohemia/i)
  })

  it('skips fields a shorter build does not print', () => {
    const rows = flat({ fps: 60, frame_time_ms: { avg: 16.7 }, players: 2, ai: 5 })
    expect(rows['Frame time'].value).toBe('16.7 ms') // no min–max range
    expect(rows['Vehicles']).toBeUndefined()
    expect(rows['Projectiles']).toBeUndefined()
    expect(rows['Streaming']).toBeUndefined()
    expect(rows['AI characters']).toBeUndefined()
  })
})

describe('perfClients', () => {
  it('returns the per-client rows, or [] when absent', () => {
    expect(perfClients(FULL)).toHaveLength(2)
    expect(perfClients(FULL)[0]).toEqual({ id: 0, pkt_loss: '0/100', rtt_ms: 14 })
    expect(perfClients(null)).toEqual([])
    expect(perfClients({ clients: [] })).toEqual([])
  })
})
