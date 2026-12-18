# Sign in with a blockchain key

One sign-in for Doc2All and a second website, built after M. Tanriverdi, "Design and Implementation of Blockchain Based
Single Sign-On Authentication System for Web Applications" (2020), [doi 10.35377/saucis.03.03.757459](https://doi.org/10.35377/saucis.03.03.757459).
It is a third choice for the second step, beside the passkey and the emailed code. The password is still needed first.

## The parts

| Part | In the paper | Here | Address on a developer's computer |
|---|---|---|---|
| Private blockchain | MultiChain | MultiChain 2.3.3, three nodes | ports 7810 to 7831, this computer only |
| Sign-in service, node 0 | A server S0 | `backend/sso/`, inside the Doc2All server | http://localhost:8010 |
| First website, node 1 | A web application | Doc2All | http://localhost:5180 |
| Second website, node 2 | A web application | The Print Shop, `second_site/app.py` (made up) | http://127.0.0.1:8030 |
| The user's key | A phone app | The key page, `frontend/wallet/` | http://127.0.0.1:5190 |

Only node 0 may write. Nodes 1 and 2 may connect and read.

## How a sign-in goes

1. The user gives email and password to Doc2All, as always.
2. The sign-in service shows a random code of 8 letters and digits. It works once, for 2 minutes, in this browser only.
3. The user types the code into the key page and opens the key with the key's password.
4. The key page signs `doc2all sign-in <code>` with the private key and sends the code, the public key and the signature.
5. The service asks node 0 whether the signature is right, whether the address is the one of this account, and whether
   the chain still calls it active. Then it writes one entry on the chain: address, website, visit and time.
6. Doc2All reads its own node 1. When the entry is there, the user is signed in.
7. In the Print Shop the user presses "Sign in with Doc2All". The service writes an entry for the shop under the hash of
   a new ticket and sends the browser back with the ticket. The shop finds the entry in its own node 2. No password.
8. When the user signs out of Doc2All, or removes the key, the service writes an end for that visit. The shop looks at
   every page and lets go.

## What is on the chain

| Stream | Key | Data |
|---|---|---|
| `users` | the public address | `status`: active or removed |
| `sessions` | the visit's id, and for another website the SHA-256 of the ticket | `type`: grant, `address`, `site`, `sid`, `at` |
| `sessions` | the visit's id | `type`: end |

What is written on a blockchain cannot be taken back, and every node can read all of it. So there is no password, no
email, no name, no file and no private key. Only Doc2All's own database knows whose address it is.

## Where this differs from the paper, and why

| The paper | Here | Why |
|---|---|---|
| User names and passwords are on the chain | Only a public address and a status | It can never be deleted there, and every node can read it (tested) |
| The server makes each private key and keeps it | The key is made and kept by the user | A stolen server database signs nobody in |
| The code is encrypted with the private key as salt, and the server repeats this to compare | A digital signature, checked with the public key | The server needs no secret |
| 6 digits | 8 letters and digits, with the purpose and the site in the signed text | It cannot be guessed, or used for something else |
| The link to a website works for 5 minutes, as often as wanted, on every website | A ticket for one website, once, within 60 seconds, in the browser that asked | A copied link opens nothing |
| Signing out is not described | Signing out ends the visit on every website | A shared computer |
| A phone app | A web page on an address of its own | Less work; the phone is safer (see the limits) |
| A copy of the server takes over when it fails | The passkey and the emailed code still work | Nobody is locked out |

## Calls

| Call | Who | What |
|---|---|---|
| POST /api/sign-in/chain/start | Password done | A code to sign |
| POST /api/sign-in/chain/finish | Password done | Waiting, or signed in |
| POST /api/chain/answer | Anyone, no cookie read | The key page sends code, public key and signature |
| GET, DELETE /api/me/chain-key | Signed in; DELETE: confirmed | The key of this account |
| POST /api/me/chain-key/link | Confirmed | A code to connect a new key |
| POST /api/sso/ticket | Signed in with the key | The address of the other website, with a ticket |

`/api/chain/answer` has no form token, because it reads no cookie: another site could send it, but not sign it.
Limits: 20 codes an hour for each user, 20 wrong answers an hour for each network address, 60 tickets an hour.

## The key page

- The key is made in the browser (secp256k1, `@noble/curves`), locked with AES-256-GCM under a key made from the key's
  password with PBKDF2-SHA-256, 600,000 rounds. Only the locked key is saved.
- It has an address of its own. For the browser it is another site, so a script on Doc2All's pages cannot read it.
- Its Content Security Policy lets only its own script run.

## Limits

- The key page is on the same computer as the browser that signs in. A harmful program on that computer can take both.
  A phone, as in the paper, or a passkey keeps the key apart.
- Someone who has the password can ask for a code and talk the user into signing it. The same is true of the paper's
  code and of an emailed code. A passkey does not have this weakness. The key page warns about it.
- All three nodes run on one computer and one node makes all the blocks. A real network needs each website to run its
  own node, and several nodes that make blocks.
- An entry is accepted as soon as a node has checked it, before it is in a block: waiting for a block would take
  seconds. The sign-in service is the only writer, so a second, different entry could come only from that service.
- The other websites see the same address, so two of them could compare their visitors.
- If the chain does not answer, nobody can sign in this way or enter the shop.
