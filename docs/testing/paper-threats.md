# Security testing: the threat model of Usman and Niaz (2018)

Method: the paper "Building Secure Web-Applications Using Threat Model" (IJITCS 10(3), 52-62) lists 21 web threats and
19 vulnerabilities. Each one was applied to Doc2All, tried against the running server code with harmless inputs, and
kept as an automated test. Tested on 15 December 2026 on Windows 11 with Django 5.2.

- The model (objectives, roles, entry and exit points, protected resources, 36 threats with STRIDE and DREAD,
  vulnerabilities, threat trees) is [`docs/threat-model/threat-model.json`](../threat-model/threat-model.json), shown
  as tables in [`docs/threat-model/README.md`](../threat-model/README.md) and in section 4.9 of the report.
- `python backend\manage.py check_threat_model` checks that every threat links to a real requirement, a real design
  row and real tests, and prints the paper's coverage measure. `--write` rebuilds the README.
- The tests are in [`backend/files/test_paper_threats.py`](../../backend/files/test_paper_threats.py) (19 tests) and
  [`backend/core/test_threat_model.py`](../../backend/core/test_threat_model.py) (the model itself, 5 tests).

## Found and fixed

| # | What was tried | Before | Protection added | Ref | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | A file named `<img src=x onerror=alert(1)>.pdf`, then its download (paper: cross-site scripting, vulnerability 1) | The name went unchanged into the download header: `filename="<img src=x onerror=alert(1)>-pages.zip"`. The pages showed it as text, so no script ran, but the header was built from raw input | Names lose `< > : " \| ? *` at upload; the header has a plain name and the full name encoded (`filename*=utf-8''...`) | SR-30 | `CrossSiteScriptingTests` |
| 2 | Reading the requirements against the paper's list | No requirement named cross-site scripting or SQL injection, although the code already avoided both | SR-30 (text shown as text, safe names and headers) and SR-31 (ids and choices only as parameters, unknown fields ignored), with three design rows | SR-30, SR-31 | `InjectionTests`, `ManipulationTests` |
| 3 | A 1 MB text with many `@` and dots given to the black-out finder (paper: denial of service) | Finished in time: nothing to fix | Kept as a test so a slower pattern is caught | SR-14 | `BlackoutTests.test_a_long_text_does_not_hold_the_finder` |

## Tried and already blocked

| Paper threat | What was tried | Result |
| --- | --- | --- |
| T-02 SQL injection | `' OR 1=1 --`, `1; DROP TABLE`, `%27` in every id in an address, and in job fields | 400 or 404; no raw SQL in the server code |
| T-03 Canonicalization | `../`, `..%2f`, `%2e%2e`, `CON`, `NUL`, a full Windows path, in ids and file names | 400 or 404; files are stored under random names |
| T-04, T-05 Query string and form field manipulation | Extra parameters; `kind`, `size`, `status`, `result` and `keep active` sent by the browser; wrong types | Ignored or 400; the server decides these itself |
| T-06 Eavesdropping | Settings with a deployment key | HTTPS only, HSTS one year, secure cookies, no framing |
| T-09, T-15, T-18 Information disclosure | Refused calls and a forced server error with debug off | Short answers, no trace, paths, library names or keys |
| T-11 Configuration secrets | Every tracked file scanned for keys and passwords; `.env`, the audit key, the database and uploads checked as ignored | None found; all ignored |
| T-21 Trace | A refused upload and a failed check | Each writes an audit line |

## Open

Eight threats wait for later steps and say which in the model: password guessing, dictionary attacks, sessions and
passkeys, other people's files with real accounts (step 5), administrator pages (step 6), and the header check on the
deployed site (step 8). Coverage measured by the app: requirements 36/36, design 36/36, testing 28/36 (77.78%).
