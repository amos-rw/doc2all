# Security testing: accounts

What was built in step 5: register with an emailed code, sign-in with a password and a required second step (emailed
code or passkey), forgot password, sessions, passkeys, notices, settings, account deletion and the two read-only
administrator calls. Every file and job got an owner. Tested on 15 December 2026 on Windows 11 with Django 5.2, with
made-up accounts only.

- Code: [`backend/accounts/`](../../backend/accounts/). Tests: [`backend/accounts/tests.py`](../../backend/accounts/tests.py)
  (28 tests, one or more per abuse case). Passkeys are tested with a software passkey
  ([`soft_passkey.py`](../../backend/accounts/soft_passkey.py)) that signs like a real device, so the real WebAuthn checks run.
- On a developer's computer each email is printed in the server window. A real mail service is set in `.env` at step 8.

## Found and fixed while building

| # | What was tried | Before | Protection added | Ref | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | Two people register the same new email; the first one confirms with their code | The password was kept on the account, so the second registration replaced it and the first person's code confirmed the second person's password | The password is kept with the code (as a hash), so the code confirms only the password typed in the same browser | SR-01, SR-25 | `test_someone_else_registering_the_same_email_cannot_set_the_password` |
| 2 | A page of the app that is not open (for example `/api/history`) with no sign-in | Before step 5 every call was open | Every call needs a full sign-in unless it is in the open list, checked for all addresses and methods | SR-07 | `test_every_other_call_needs_a_sign_in` |
| 3 | Another user's file and job ids | Before step 5 an id was enough | Every file and job is looked up only among the user's own: "not found" otherwise | SR-04 | `test_another_users_file_is_not_found` |

## Tried and blocked

| Abuse case | What was tried | Result |
| --- | --- | --- |
| AC-07 Password guessing | 5 wrong passwords in a row, then the right one | Locked for 15 minutes, with the wait in the answer; 5 "Refused" audit lines with the user id |
| AC-07 | A short password at register and at reset | Refused: 12 characters or more. Stored as Argon2id |
| AC-14 Password only | Every account call after the password step | 401 until the second step is done; a new session key then |
| AC-08 Old session | A session idle 31 minutes; a key after sign-out; the half-done key after sign-in | 401 each time |
| AC-13 Codes | 5 wrong codes, the right code after that, a used code, a 4th code in an hour | Dead after 5; once only; 3 an hour; only keyed hashes are stored |
| AC-15 Finding accounts | Register and forgot password with known and unknown emails; wrong email and wrong password | The same answers. The owner of a known email gets an email instead. No code works for an unknown email |
| AC-15 Take-over by reset | Reset without the passkey when the account has one; using the reset to reach files | Refused; the reset opens nothing else. A reset ends every session and is emailed |
| AC-16 Fake site | A passkey answer made for another page address and for another domain; an old answer; a passkey of another account | Refused |
| AC-18 Open session | Password, email, passkeys, email codes, account deletion and "this was me" without the second step again; after 6 minutes | 403 "Do your second step again." |
| AC-18 | A new device, a password change, an email change | Pinned notice and an email (to the old address for an email change). "Not me" ends the other sessions |
| AC-10 Administrator | The admin calls as a user; their answers with a file named `private-letter.pdf` | 404 for a user; the admin sees ids, times and results only |
| SR-28 Last way in | Email codes off with one passkey; removing a passkey when only two remain and codes are off | Refused |

## Open

- Email is printed in the server window. A real mail service, with the password in `.env`, comes at step 8.
- Passkeys were tested with the software passkey and the real WebAuthn checks, not yet with a phone or a security key.
- An emailed code can still be typed into a fake site by a person who is fooled (D-13 is partly tested). A passkey cannot.
  HTTPS on the deployed site is step 8.
- Anyone who knows an email can lock that account for 15 minutes with 5 wrong passwords. This is the cost of SR-02; the
  lock does not stop a reset, and one network address is refused after 20 failures in 10 minutes.
