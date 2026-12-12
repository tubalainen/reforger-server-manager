import { describe, expect, it } from 'vitest'
import { endText, formatDuration, historyQuery, steamUrl } from '../playerHistory'

describe('formatDuration', () => {
  it('reads like the uptime', () => {
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(45)).toBe('45s')
    expect(formatDuration(125)).toBe('2m')
    expect(formatDuration(3 * 3600 + 5 * 60)).toBe('3h 5m')
    expect(formatDuration(2 * 86400 + 3600)).toBe('2d 1h')
  })
})

describe('endText', () => {
  it('says how a session ended', () => {
    expect(endText({ online: true })).toBe('Still on')
    expect(endText({ online: false, end_reason: 'left', reason_code: 9 })).toBe('Left (reason 9)')
    expect(endText({ online: false, end_reason: 'left', reason_code: null })).toBe('Left')
    expect(endText({ online: false, end_reason: 'server_stopped' })).toBe('Server stopped')
    expect(endText({ online: false, end_reason: 'replaced' })).toBe('Rejoined')
  })
})

describe('historyQuery', () => {
  it('leaves out what is empty', () => {
    expect(historyQuery({})).toBe('')
    expect(historyQuery({ instanceId: null, q: '  ' })).toBe('')
  })

  it('sends the filters', () => {
    const q = new URLSearchParams(historyQuery({ instanceId: 3, q: ' Matt ', limit: 100, offset: 200 }).slice(1))
    expect(q.get('instance_id')).toBe('3')
    expect(q.get('q')).toBe('Matt')
    expect(q.get('limit')).toBe('100')
    expect(q.get('offset')).toBe('200')
  })

  it('makes the To day inclusive', () => {
    const q = new URLSearchParams(historyQuery({ since: '2026-12-10', until: '2026-12-10' }).slice(1))
    const span = new Date(q.get('until')) - new Date(q.get('since'))
    expect(span).toBe(24 * 3600 * 1000)
  })
})

describe('steamUrl', () => {
  it('links the profile', () => {
    expect(steamUrl('76561198000000001')).toBe('https://steamcommunity.com/profiles/76561198000000001')
    expect(steamUrl(null)).toBe(null)
  })
})

describe('historyQuery online', () => {
  it('asks for who is on now', () => {
    expect(historyQuery({ online: true })).toBe('?online=true')
    expect(historyQuery({ online: false })).toBe('?online=false')
  })
})
