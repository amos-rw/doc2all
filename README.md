# Doc2All 🐱

**Scan, convert and clean your documents safely.**

Doc2All is a web app that works on documents. It turns a Word, PowerPoint or PDF file into another format, reads the text
from a scanned page, and **checks and cleans every file** on the way. It then shows a safety report as proof.

It is a project for the module *Application Security Technologies*, to show security at **every step of the software
development life cycle (SDLC)**.

> Status: requirements and design written. All pages work. Upload, convert (Word and PowerPoint to PDF, and PDF to
> images), clean (Word, PowerPoint, pictures and PDF), scan to text and black out run on the server and have been security tested
> ([upload and convert](docs/testing/upload-and-convert.md), [PDF to images](docs/testing/pdf-to-images.md),
> [clean](docs/testing/clean.md), [scan to text](docs/testing/scan-to-text.md), [black out](docs/testing/blackout.md)); accounts are real: password, a required second step (emailed code or passkey), forgot password and sessions ([accounts](docs/testing/accounts.md)). Emails are printed in the server window. **For a developer's own computer only.**

## What it does

| Feature | What makes it safe |
| --- | --- |
| Scan to text (OCR) | Runs on our server. An outside service is used only with the user's consent, per file |
| Convert (Word or PowerPoint to PDF, PDF to images) | The file is checked first and opened in a sandbox with limits |
| Clean a file | What runs by itself is always removed. The user chooses what else to remove or keep |
| Black out personal data | The text is removed from the file, not only covered |
| Safety report and history | Says what was found, removed and kept, and when the file is deleted |
| Accounts | Password plus a required second step (passkey or emailed code), deletion of the account, notices |

## Read before writing code

| Document | What is in it |
| --- | --- |
| [Report text](docs/02-doc2all-report.md) | Requirements (FR, NFR, SR), abuse cases, threat model, screens. **The source of truth** |
| [Report PDF](docs/Doc2All-Report.pdf) | The same report, as printed |
| [Design index](docs/design/README.md) | Where each design lives and how to rebuild it |
| [Security rules](docs/design/security-rules.md) | What every feature must check, with the limits |
| [Screens](docs/design/screens.md) | The eleven screens, their views and rules |
| [Data model](docs/design/data-model.md) | What is saved, how it connects, when it is removed |
| [Server interfaces](docs/design/server-interfaces.md) | Every call the browser can make, who may make it, what is checked |
| [Development plan](docs/development.md) | Tools, code reused from our earlier project, build order |
| Security testing: [upload and convert](docs/testing/upload-and-convert.md), [PDF to images](docs/testing/pdf-to-images.md), [clean](docs/testing/clean.md), [scan to text](docs/testing/scan-to-text.md), [black out](docs/testing/blackout.md), [threats of Usman and Niaz](docs/testing/paper-threats.md) | What was attacked, what was found and fixed, what is open |
| [Threat model](docs/threat-model/README.md) | 36 threats with STRIDE and DREAD, linked to requirements, design and tests |
| [Concept](docs/01-concept.md) | The first idea, in one page |

## Tools

Chosen by us (the module leaves the choice open): **Django and Django REST Framework** for the server, **React** for the
browser, **PostgreSQL** for the database (SQLite while the features are built), **LibreOffice** and **Tesseract** for
processing. All are free and open source.

## Running the app

Needs Python 3.12 or newer, Node 22.22 or newer, LibreOffice and Tesseract. No keys or passwords are needed on a
developer's computer. The commands are for Windows PowerShell, from the project folder.

Set up once:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt
.venv\Scripts\python backend\manage.py migrate
.venv\Scripts\python backend\manage.py check_tools
npm.cmd --prefix frontend install
```

Start the server in one window:

```
.venv\Scripts\python backend\manage.py runserver 8010
```

Start the pages in a second window, then open <http://localhost:5180>:

```
npm.cmd --prefix frontend run dev
```

Every page uses the server. Make two made-up accounts once (this works only in development mode):

```
.venv\Scripts\python backend\manage.py make_demo_users
```

| Made-up sign-in | Value |
| --- | --- |
| User | `amos@example.com` |
| Administrator | `admin@example.com` |
| Password | `doc2all-demo-pass` |
| Emailed code | printed in the server window: look for `Your Doc2All code` |

Try files with the made-up documents in `samples/public/`. A passkey works in a browser that offers one on `localhost`.
`make_admin <email>` gives the administrator role; no page can.

### Sign in with a blockchain key

Optional: one sign-in for Doc2All and a small second website ([design](docs/design/blockchain-sign-in.md)). Needs
[MultiChain 2.3.3](https://www.multichain.com/download-community/): unzip it into `%LOCALAPPDATA%\Doc2All\multichain`, or
set `MULTICHAIN_PATH` in `.env`. Then start three more windows:

```
.venv\Scripts\python backend\manage.py run_chain
npm.cmd --prefix frontend run key
.venv\Scripts\python second_site\app.py
```

1. Make a key on the key page, <http://127.0.0.1:5190>.
2. Connect it in Doc2All: **Settings**, **Add a blockchain key**.
3. Sign out, open the second website, <http://127.0.0.1:8030>, and sign in with Doc2All.

In the demo (`run demo`, no server) every code is `123456`, a passkey is pretended, and the **Demo** button makes time
pass, adds a security notice or starts again.

| To | Run |
| --- | --- |
| See every page without the server | `npm.cmd --prefix frontend run demo` |
| Test the server and its protections | `.venv\Scripts\python backend\manage.py test core accounts files sso` |
| Check the threat model and print its coverage | `.venv\Scripts\python backend\manage.py check_threat_model` |
| Check that no audit line was altered | `.venv\Scripts\python backend\manage.py check_audit` |
| Check the demo server against the design | `npm.cmd --prefix frontend test` |

`check_tools` really uses LibreOffice and Tesseract on made-up pages. If they are in an unusual place, copy
`.env.example` to `.env` and set the paths. This is development mode, only for your own computer. Setting
`DJANGO_SECRET_KEY` turns it off.

## Folders

| Folder | What is in it |
| --- | --- |
| `backend/` | The Django server: `core/` (programs, limits, audit), `accounts/` (sign-in, passkeys, notices), `files/` (upload, convert, history), `sso/` (sign-in with a blockchain key) |
| `frontend/` | The React pages. `src/api/mock/` is the demo server, `wallet/` the key page |
| `second_site/` | The Print Shop, a made-up second website for the one sign-in |
| `docs/` | The report, the designs and the development plan |
| `docs/design/` | Sources and builders for the diagram, the screens and the report |
| `samples/public/` | Made-up test documents (never real personal data) |

## Rebuilding the report

Needs Python with `markdown` and `pymupdf`, and Google Chrome. Run from the project folder, in this order:

```
python -I docs/design/build_threat_model.py
python -I docs/design/build_screens.py
python -I docs/design/build_screen_shots.py
python -I docs/design/build_screens_doc.py
python -I docs/design/build_data_model.py
python -I docs/design/build_server_interfaces.py
python -I docs/design/build_report.py
```

Then print `docs/design/doc2all-report.html` to PDF with headless Chrome:

```
chrome --headless=new --no-pdf-header-footer --virtual-time-budget=10000 --print-to-pdf=<out.pdf> file:///<full path>/doc2all-report.html
```

## Ground rules (security first)

- No secrets in git. Keys and passwords live in `.env`, which is ignored. Share `.env.example` with fake values.
- No real documents in git. Test with made-up files only.
- Each piece is made to work, then protected and tested, before the next one. The threats are already in the report.
- The server decides a file's type from its name and first bytes, never the browser.
