import { api } from './api'

// The optional hoster key (HOSTER_KEY in the host's .env): when it is set, adding
// and deleting a server ask for it. /api/version says whether it is set; the key
// itself never leaves .env, and the page keeps a typed one only in the open form.

export const HOSTER_KEY_HEADER = 'X-Hoster-Key'

let asked = null

// Whether this install wants the key. Asked once per page load; a failed ask is
// forgotten, so the next dialog asks again (the server refuses without it anyway).
export function hosterKeyRequired() {
  if (!asked) {
    asked = api('/api/version')
      .then((v) => Boolean(v?.hoster_key_required))
      .catch(() => {
        asked = null
        return false
      })
  }
  return asked
}

// The headers a request carries the typed key in; none when nothing was typed.
export function hosterKeyHeaders(key) {
  return key ? { [HOSTER_KEY_HEADER]: key } : {}
}

export function _resetHosterKey() {
  asked = null
}
