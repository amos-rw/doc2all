// The key page: a small wallet on an address of its own, so that nothing on Doc2All's pages can reach the key.
import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/nunito'
import '../src/styles/design.css'
import '../src/styles/cat.css'
import '../src/styles/app.css'
import Cat from '../src/components/Cat.jsx'
import { Alert, Field, useAction } from '../src/components/ui.jsx'
import { answerCode, forgetKey, makeKey, savedKey } from './key.js'

const DONE = {
  'sign-in': 'Signed. Go back to Doc2All: you are being signed in.',
  link: 'Connected. From now on this key can sign you in to Doc2All.',
}

function KeyPage() {
  const [key, setKey] = useState(savedKey)
  const [done, setDone] = useState('')
  const [bad, setBad] = useState(false)
  const say = bad ? 'That did not work.' : done ? 'Done!' : key ? 'I keep your key here.' : 'Let us make your key.'
  return (
    <main className="m-auth">
      <div className="m-catp" data-mood={bad ? 'alert' : 'hello'}>
        <span className="m-brand">
          Doc<b>2</b>All key
        </span>
        <Cat mood={bad ? 'alert' : 'hello'} />
        <div className="bubble" aria-live="polite">
          {say}
        </div>
      </div>
      <div className="m-form">
        <div className="m-form-in">
          {key ? <UseKey done={done} setDone={setDone} setBad={setBad} onForget={() => { forgetKey(); setKey(null); setDone('') }} /> : <MakeKey onMade={setKey} />}
        </div>
      </div>
    </main>
  )
}

function MakeKey({ onMade }) {
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [busy, error, run] = useAction()
  const submit = (event) => {
    event.preventDefault()
    run(async () => {
      if (password.length < 10) throw new Error('Use 10 or more characters.')
      if (password !== again) throw new Error('The two passwords are not the same.')
      onMade(await makeKey(password))
    })
  }
  return (
    <>
      <h1 className="m-h">Make your blockchain key</h1>
      <span className="m-sub">The key is made and kept in this browser. Doc2All never sees it.</span>
      {error && <Alert>{error}</Alert>}
      <form className="stack" onSubmit={submit}>
        <Field label="Key password" type="password" autoComplete="new-password" required value={password} onChange={setPassword} />
        <Field label="Key password again" type="password" autoComplete="new-password" required value={again} onChange={setAgain} />
        <button className="mbtn" disabled={busy}>
          Make my key
        </button>
      </form>
      <span className="note">Choose another password than the one of your account. If you forget it, make a new key.</span>
    </>
  )
}

function UseKey({ done, setDone, setBad, onForget }) {
  const [purpose, setPurpose] = useState('sign-in')
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  const [asking, setAsking] = useState(false)
  const [busy, error, run] = useAction()
  const choose = (value) => {
    setPurpose(value)
    setDone('')
  }
  const submit = (event) => {
    event.preventDefault()
    setDone('')
    setBad(false)
    run(async () => {
      try {
        await answerCode(purpose, code, password)
      } catch (problem) {
        setBad(true)
        throw problem
      } finally {
        setPassword('')
      }
      setDone(DONE[purpose])
      setCode('')
    })
  }
  return (
    <>
      <h1 className="m-h">Use your key</h1>
      <nav className="tabs" aria-label="What for">
        {[['sign-in', 'Sign in'], ['link', 'Connect to my account']].map(([value, label]) => (
          <button key={value} type="button" className={purpose === value ? 'on' : ''} aria-pressed={purpose === value} onClick={() => choose(value)}>
            {label}
          </button>
        ))}
      </nav>
      <span className="m-sub">{purpose === 'link' ? 'Type the code that Doc2All shows in Settings.' : 'Type the code that Doc2All shows while you sign in.'}</span>
      {error && <Alert>{error}</Alert>}
      {done && <Alert tone="good">{done}</Alert>}
      <form className="stack" onSubmit={submit}>
        <Field label="Code" autoComplete="off" spellCheck={false} required maxLength={12} placeholder="ABCD-2345" value={code} onChange={setCode} />
        <Field label="Key password" type="password" autoComplete="current-password" required value={password} onChange={setPassword} />
        <button className="mbtn" disabled={busy || code.replace(/[\s-]/g, '').length !== 8}>
          {busy ? 'Signing…' : purpose === 'link' ? 'Connect' : 'Sign the code'}
        </button>
      </form>
      <span className="note">Only sign a code that you asked for yourself, a moment ago.</span>
      {asking ? (
        <div className="pair">
          <button className="mbtn danger" onClick={onForget}>
            Delete the key
          </button>
          <button className="mbtn ghost" onClick={() => setAsking(false)}>
            Keep it
          </button>
        </div>
      ) : (
        <button className="link" onClick={() => setAsking(true)}>
          Delete this key from this browser
        </button>
      )}
    </>
  )
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <KeyPage />
  </StrictMode>,
)
