// Asks this device for a passkey (WebAuthn). The server sends the options with a new challenge and checks the answer;
// the private key never leaves the device (SR-28). In demo mode the "options" are only a word, and we pretend.
import { ApiError } from './errors.js'

const pretend = () => new Promise((resolve) => setTimeout(() => resolve('demo-passkey'), 900))

const toBytes = (text) => {
  const plain = text.replace(/-/g, '+').replace(/_/g, '/')
  return Uint8Array.from(atob(plain + '='.repeat((4 - (plain.length % 4)) % 4)), (c) => c.charCodeAt(0))
}
const toText = (buffer) =>
  buffer ? btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '') : null

function deviceRefused(error) {
  if (error?.name === 'NotAllowedError') return new ApiError(400, 'passkey_cancelled', 'The passkey was not used. Try again.')
  if (error?.name === 'InvalidStateError') return new ApiError(400, 'passkey_exists', 'This device already has a passkey for Doc2All.')
  return new ApiError(400, 'passkey_failed', 'This device could not use a passkey.')
}

const known = (list = []) => list.map((item) => ({ ...item, id: toBytes(item.id) }))

export async function usePasskeyOnDevice(options) {
  if (typeof options !== 'object' || options === null) return pretend()
  if (!window.PublicKeyCredential) throw new ApiError(400, 'no_passkeys', 'This browser cannot use passkeys.')
  let found
  try {
    found = await navigator.credentials.get({
      publicKey: { ...options, challenge: toBytes(options.challenge), allowCredentials: known(options.allowCredentials) },
    })
  } catch (error) {
    throw deviceRefused(error)
  }
  const r = found.response
  return {
    id: found.id,
    rawId: toText(found.rawId),
    type: found.type,
    response: {
      clientDataJSON: toText(r.clientDataJSON),
      authenticatorData: toText(r.authenticatorData),
      signature: toText(r.signature),
      userHandle: toText(r.userHandle),
    },
  }
}

export async function createPasskeyOnDevice(options) {
  if (typeof options !== 'object' || options === null) return pretend()
  if (!window.PublicKeyCredential) throw new ApiError(400, 'no_passkeys', 'This browser cannot use passkeys.')
  let made
  try {
    made = await navigator.credentials.create({
      publicKey: {
        ...options,
        challenge: toBytes(options.challenge),
        user: { ...options.user, id: toBytes(options.user.id) },
        excludeCredentials: known(options.excludeCredentials),
      },
    })
  } catch (error) {
    throw deviceRefused(error)
  }
  return {
    id: made.id,
    rawId: toText(made.rawId),
    type: made.type,
    response: {
      clientDataJSON: toText(made.response.clientDataJSON),
      attestationObject: toText(made.response.attestationObject),
      transports: made.response.getTransports?.() || [],
    },
  }
}
