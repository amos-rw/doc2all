// Another website sent the user here to sign in. Signed in already: straight back, without asking again.
import { useEffect, useRef, useState } from 'react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router'
import { api } from '../api/calls.js'
import { Alert, AuthLayout, useAction } from '../components/ui.jsx'
import { homeFor, useSession } from '../state/session.jsx'

const PLACE = 'connect_to'

// Where to go on after signing in: kept in this tab only, and only for this page's own addresses.
export function waitingConnection() {
  const kept = sessionStorage.getItem(PLACE) || ''
  return /^\/connect\/[a-z]+\?state=[\w-]{20,100}$/.test(kept) ? kept : null
}

export default function Connect() {
  const { site } = useParams()
  const [search] = useSearchParams()
  const state = search.get('state') || ''
  const { session, setSession } = useSession()
  const [going, setGoing] = useState(false)
  const [busy, error, run] = useAction()
  const signedIn = session.state === 'signed_in'
  const asked = useRef(false) // one ticket for each visit

  useEffect(() => {
    if (!signedIn || asked.current) return
    asked.current = true
    sessionStorage.removeItem(PLACE)
    run(async () => {
      const { url } = await api.ssoTicket(site, state)
      setGoing(true)
      window.location.assign(url)
    })
  }, [signedIn]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!signedIn) {
    sessionStorage.setItem(PLACE, `/connect/${site}?state=${state}`)
    return <Navigate to={homeFor(session)} replace />
  }
  const again = () =>
    run(async () => {
      sessionStorage.setItem(PLACE, `/connect/${site}?state=${state}`)
      setSession(await api.signOut())
    })
  return (
    <AuthLayout mood={error ? 'alert' : 'checking'} say={error ? 'Not yet.' : 'Taking you there…'}>
      <h1 className="m-h">{error ? 'Use your blockchain key' : 'Opening the other website'}</h1>
      {error ? <Alert>{error}</Alert> : <span className="m-sub">{busy || going ? 'One moment. You do not need to sign in again.' : ''}</span>}
      {error && (
        <>
          <button className="mbtn" onClick={again}>
            Sign in again with my key
          </button>
          <div className="links">
            <Link to="/settings/security">I have no blockchain key yet</Link>
          </div>
        </>
      )}
    </AuthLayout>
  )
}
