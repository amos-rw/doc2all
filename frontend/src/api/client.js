// Every call to the server goes through here. Two ways to run:
//   the server (npm run dev): every call goes to the Django server on port 8010
//   demo (npm run demo): everything is answered in the browser by src/api/mock, no server needed
import { ApiError } from './errors.js'

export const isDemo = import.meta.env.MODE === 'demo'
export const onThisComputer = !isDemo && import.meta.env.DEV // the server prints emails in its window

const NO_SERVER = 'The server is not answering. Is it running on port 8010?'

let formToken = '' // the server's, fetched when first needed
let signedOutListener = () => {}

export function onSignedOut(listener) {
  signedOutListener = listener
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function fetchFormToken() {
  const response = await fetch('/api/session', { credentials: 'same-origin' }).catch(() => null)
  if (response?.ok) formToken = (await response.json()).formToken
}

async function send(method, path, body, again = false) {
  const headers = {}
  let payload
  if (body instanceof Blob) {
    payload = new FormData()
    payload.append('file', body, body.name)
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  if (method !== 'GET') {
    if (!formToken || again) await fetchFormToken()
    headers['X-CSRFToken'] = formToken
  }
  let response
  try {
    response = await fetch(path, { method, headers, body: payload, credentials: 'same-origin' })
  } catch {
    throw new ApiError(503, 'no_server', NO_SERVER)
  }
  const isJson = response.headers.get('Content-Type')?.includes('json')
  if (!response.ok) {
    const data = isJson ? await response.json() : {}
    if (data.error === 'token' && !again) return send(method, path, body, true) // the token was out of date
    const fallback = response.status >= 500 && !isJson ? NO_SERVER : 'Something went wrong.'
    throw new ApiError(response.status, data.error, data.message || fallback, data)
  }
  if (isJson) {
    const data = await response.json()
    if (data?.formToken) formToken = data.formToken // a new one after each sign-in or sign-out
    return data
  }
  return { blob: await response.blob(), name: fileName(response.headers.get('Content-Disposition') || '') }
}

// Names with letters outside plain English arrive as filename*=utf-8''...
function fileName(header) {
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(header)?.[1]
  if (encoded) return decodeURIComponent(encoded)
  return /filename="((?:[^"\\]|\\.)*)"/.exec(header)?.[1].replace(/\\(.)/g, '$1') || 'download'
}

export async function request(method, path, body) {
  try {
    let data
    if (isDemo) {
      const server = await import('./mock/server.js')
      await pause(220) // a real server takes a moment
      data = await server.handle(method, path, body)
    } else {
      data = await send(method, path, body)
    }
    return data
  } catch (error) {
    if (error.status === 401) signedOutListener()
    throw error
  }
}
