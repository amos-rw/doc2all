# Security testing: sign in with a blockchain key

What was built: a third choice for the second step, and one sign-in for Doc2All and a small second website, after
Tanriverdi (2020). See the [design](../design/blockchain-sign-in.md). Tested on 18 and 19 December 2026 on Windows 11 with
MultiChain 2.3.3 (Community), with made-up accounts only.

- Code: [`backend/sso/`](../../backend/sso/), [`frontend/wallet/`](../../frontend/wallet/), [`second_site/app.py`](../../second_site/app.py).
- Tests: [`backend/sso/tests.py`](../../backend/sso/tests.py), 28 tests. They start a real chain of three nodes and the real
  second website, and take about two minutes. Without MultiChain they are skipped.
- The tests sign with a software key. The key page itself was used in headless Chrome: make a key, connect it, sign in, open
  the shop, go in again without a password, sign out.

## Found and fixed while building

| # | What was found | Fix |
| --- | --- | --- |
| 1 | The nodes listened on every network of the computer | They listen on 127.0.0.1 only |
| 2 | When the service had a second address allowed to write, MultiChain chose between them, and the websites refused what the second one wrote | The service always writes from the one address that the websites trust |
| 3 | Removing a key left the visits it had opened on other websites running | Removing a key ends them |
| 4 | The test "every call needs a sign-in" looked at three lists of addresses, so a new app was not covered | It looks at every list |
| 5 | In development the page asked for two codes at once, and the second ended the first | It asks once |

## Tried and blocked

| What was tried | Result | Test |
| --- | --- | --- |
| The password without the key, and the key without the password | 401 for every call | `test_password_then_key_signs_in`, `test_a_key_without_the_password_gives_nothing` |
| Another key, also one that belongs to another user | Refused, with an audit line | `test_another_key_is_refused`, `test_another_users_key_is_refused` |
| The same answer twice | The second is refused | `test_an_answer_works_once` |
| A signature made for connecting a key, for another site or for another code | Refused | `test_a_signature_for_one_purpose_or_code_is_no_use_for_another` |
| A code older than 2 minutes | Refused | `test_an_old_code_is_refused` |
| The answer picked up by another browser | Only the browser that asked is signed in | `test_the_answer_opens_only_the_browser_that_asked` |
| Guessing codes | Stopped after 20 an hour | `test_guessing_codes_is_stopped` |
| A removed key, or a key that another account used | Refused for good | `test_a_removed_key_opens_nothing`, `test_one_key_serves_one_account_only_once` |
| A website's node writes "this person was let in" | MultiChain refuses: no permission | `test_only_the_sign_in_service_can_write` |
| An entry by another address that does have permission | The websites ignore it | `test_an_entry_by_another_writer_is_ignored` |
| A record changed on the disk of one node | That node refuses to start ("Corrupted block database"); the other copies stay right | `test_a_changed_record_is_noticed` |
| A ticket used twice, in another browser, made up, too old, or for another website | Refused, with the reason | `SecondWebsiteTests` |
| A sign-in pushed on someone: the link opened in a browser that did not ask | Refused | `test_a_sign_in_that_started_elsewhere_is_refused` |
| A ticket sent to an address that is not ours | Refused: the address comes from the settings | `test_tickets_need_a_key_sign_in_and_a_known_site` |
| The calls without the form token | 403 | `test_every_call_that_uses_the_cookie_needs_the_form_token` |
| The chain switched off | This way answers 503; the emailed code still signs in | `test_without_the_chain_this_way_is_closed_and_the_others_still_work` |
| A script put into the key page | Blocked by its Content Security Policy | by hand, in Chrome |

## A weakness of the paper, shown

The paper keeps user names and passwords in the stream `users` and says that only the server S0 has it. In MultiChain every
node receives every entry, and a website's node could subscribe to `users` and read it (`test_any_node_can_read_the_users_stream`).
So nothing personal is written there (`test_nothing_personal_is_written_on_the_chain`).

## Measured

Laptop with an Intel Core i5-7300U, all nodes on it, 30 times each:

| What | Middle value | Range |
| --- | --- | --- |
| Check one signature | 5.9 ms | 2.4 to 29.7 |
| Write one entry | 27.4 ms | 15.2 to 48.4 |
| From writing until Doc2All's node shows it | 577 ms | 329 to 986 |
| From writing until the shop's node shows it | 568 ms | 351 to 1168 |
| Read one visit | 9.4 ms | 8.5 to 37.1 |
| One entry on the chain | 349 bytes | |

## Left open

- Nodes on separate servers, more than one node that makes blocks, and a key on a phone: not built, not tested.
- Other browsers than Chrome, and the key page by keyboard only: not checked.
- The threat model does not have the new parts yet.
