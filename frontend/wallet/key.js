// The user's blockchain key: made here, locked with a password here, used here. It is never sent anywhere.
import { secp256k1 } from '@noble/curves/secp256k1.js'
import { sha256 } from '@noble/hashes/sha2.js'

const PLACE = 'doc2all_key'
const ROUNDS = 600_000 // makes every guess of the key password slow
const SITE = 'doc2all'

const bytes = (text) => new TextEncoder().encode(text)
const hex = (data) => Array.from(data, (b) => b.toString(16).padStart(2, '0')).join('')
const b64 = (data) => btoa(String.fromCharCode(...data))
const unb64 = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0))

export const savedKey = () => JSON.parse(localStorage.getItem(PLACE) || 'null')
export const forgetKey = () => localStorage.removeItem(PLACE)

async function lockKey(password, salt) {
  const base = await crypto.subtle.importKey('raw', bytes(password), 'PBKDF2', false, ['deriveKey'])
  return crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: ROUNDS }, base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
}

export async function makeKey(password) {
  const secret = secp256k1.utils.randomSecretKey()
  const salt = crypto.getRandomValues(new Uint8Array(16))
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const locked = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, await lockKey(password, salt), secret))
  const saved = { publicKey: hex(secp256k1.getPublicKey(secret, true)), salt: b64(salt), iv: b64(iv), locked: b64(locked) }
  secret.fill(0)
  localStorage.setItem(PLACE, JSON.stringify(saved))
  return saved
}

async function openKey(password) {
  const saved = savedKey()
  try {
    const opened = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: unb64(saved.iv) }, await lockKey(password, unb64(saved.salt)), unb64(saved.locked))
    return new Uint8Array(opened)
  } catch {
    throw new Error('That is not the password of this key.')
  }
}

// The chain's own message format, so a MultiChain node can check the signature itself.
function digest(text) {
  const magic = bytes('MultiChain Signed Message:\n')
  const words = bytes(text)
  return sha256(sha256(new Uint8Array([magic.length, ...magic, words.length, ...words])))
}

export function signText(secret, text) {
  const signature = secp256k1.sign(digest(text), secret, { prehash: false, format: 'recovered' })
  signature[0] += 31 // which public key it was, in the chain's way of writing
  return b64(signature)
}

// purpose: "sign-in" or "link". It is part of what is signed, so one cannot be used as the other.
export async function answerCode(purpose, code, password) {
  const plain = code.replace(/[\s-]/g, '').toUpperCase()
  const secret = await openKey(password)
  const signature = signText(secret, `${SITE} ${purpose} ${plain}`)
  secret.fill(0)
  const response = await fetch('/api/chain/answer', {
    method: 'POST',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code: plain, publicKey: savedKey().publicKey, signature }),
  }).catch(() => null)
  if (!response?.ok) {
    const answer = await response?.json().catch(() => null)
    throw new Error(answer?.message || 'Doc2All is not answering.')
  }
}
