// The blockchain key: the code to sign, and its card in Settings.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/calls.js'
import { day } from '../lib/helpers.js'
import { useConfirm } from '../state/confirm.jsx'
import { Alert, Dialog, Field, Icon, useAction } from './ui.jsx'

export const KEY_PAGE = import.meta.env.VITE_KEY_PAGE || 'http://127.0.0.1:5190'

// Shows the code and asks the server again and again until the key has signed it. `check` answers true when it has.
export function CodeToSign({ ask, check, onDone, tab }) {
  const [shown, setShown] = useState(null)
  const [left, setLeft] = useState(0)
  const [busy, error, run, setError] = useAction()
  const start = useCallback(
    () =>
      run(async () => {
        const answer = await ask()
        setShown({ code: answer.code, until: Date.now() + answer.seconds * 1000 })
        setLeft(answer.seconds)
      }),
    [ask], // eslint-disable-line react-hooks/exhaustive-deps
  )
  const asked = useRef(false) // once for each time this is opened: a second code would end the first
  useEffect(() => {
    if (asked.current) return
    asked.current = true
    start()
  }, [start])

  useEffect(() => {
    if (!shown) return undefined
    let stopped = false
    const tick = async () => {
      const seconds = Math.ceil((shown.until - Date.now()) / 1000)
      setLeft(Math.max(0, seconds))
      try {
        const done = await check()
        if (stopped) return
        if (done) return onDone(done)
        if (seconds <= -5) throw new Error('The code is too old. Ask for a new one.')
      } catch (problem) {
        if (stopped) return
        setError(problem.message)
        setShown(null)
        return
      }
      timer = setTimeout(tick, 1000)
    }
    let timer = setTimeout(tick, 1000)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [shown]) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      {error && <Alert>{error}</Alert>}
      {shown && (
        <>
          <div className="chaincode" aria-label="Code to sign">
            {shown.code}
          </div>
          <span className="note center">Works once, for {left} more seconds.</span>
          <ol className="chainsteps">
            <li>
              Open your{' '}
              <a href={KEY_PAGE} target="_blank" rel="noopener noreferrer">
                key page
              </a>
              .
            </li>
            <li>Choose “{tab}” and type this code.</li>
            <li>Come back here. This page goes on by itself.</li>
          </ol>
        </>
      )}
      {!shown && !busy && (
        <button className="mbtn" onClick={start}>
          New code
        </button>
      )}
    </>
  )
}

export function ChainKeyCard({ refreshAll }) {
  const confirmed = useConfirm()
  const [key, setKey] = useState(undefined)
  const [adding, setAdding] = useState(false)
  const [busy, error, run] = useAction()
  const load = useCallback(async () => setKey((await api.chainKey()).key), [])
  useEffect(() => {
    run(load)
  }, [load]) // eslint-disable-line react-hooks/exhaustive-deps

  const remove = () =>
    run(async () => {
      await confirmed(`Before I remove the blockchain key "${key.name}".`, () => api.removeChainKey())
      await load()
      await refreshAll()
    })
  if (key === undefined) return null
  return (
    <section className="card">
      <div className="rowx">
        <div>
          <b>Blockchain key</b>
          <div className="note">One sign-in for Doc2All and its partner websites.</div>
        </div>
        {!key && (
          <button className="mbtn sm" onClick={() => setAdding(true)}>
            Add a blockchain key
          </button>
        )}
      </div>
      {error && <Alert>{error}</Alert>}
      {key ? (
        <div className="rowx">
          <div className="chainkey">
            <span className="keyicon">{Icon.key}</span> {key.name} <span className="note">added {day(key.addedAt)}</span>
            <div className="note">Public address: {key.address}</div>
          </div>
          <button className="mbtn sm ghost" disabled={busy} onClick={remove} aria-label={`Remove ${key.name}`}>
            Remove
          </button>
        </div>
      ) : (
        <span className="note">No blockchain key yet.</span>
      )}
      {adding && (
        <AddKey
          onClose={() => setAdding(false)}
          onDone={() => {
            setAdding(false)
            run(load)
            refreshAll()
          }}
        />
      )}
    </section>
  )
}

function AddKey({ onClose, onDone }) {
  const confirmed = useConfirm()
  const [name, setName] = useState('')
  const [ready, setReady] = useState(false)
  const ask = useCallback(() => confirmed('Before I add a blockchain key.', () => api.linkChainKey(name)), [confirmed, name])
  return (
    <Dialog title="Add a blockchain key" sub={ready ? 'Connect your key with this code.' : 'Give it a name you will recognise.'} onClose={onClose}>
      {ready ? (
        <CodeToSign ask={ask} check={async () => (await api.chainKey()).key} onDone={onDone} tab="Connect to my account" />
      ) : (
        <form
          className="stack"
          onSubmit={(event) => {
            event.preventDefault()
            setReady(true)
          }}
        >
          <Field label="Name" required maxLength={40} placeholder="For example Laptop" value={name} onChange={setName} />
          <button className="mbtn" disabled={!name.trim()}>
            Show the code
          </button>
        </form>
      )}
      <button className="link center" onClick={onClose}>
        Cancel
      </button>
    </Dialog>
  )
}
