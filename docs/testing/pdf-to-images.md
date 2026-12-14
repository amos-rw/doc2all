# Security testing: PDF to images

Method: first make the piece work, then attack it with harmless trick files, add protections, and attack it again.
Tested on 14 December 2026 on Windows 11 with PDFium 159 (pypdfium2 5.15.2) and Django 5.2. The trick files are built
by [`backend/files/attacks.py`](../../backend/files/attacks.py); they only reach a listener that the test starts.

The attacks are repeated as automated tests in [`backend/files/test_security.py`](../../backend/files/test_security.py)
(`PdfTests`).

## How it is built

- A PDF is opened only by a **separate program**, [`backend/files/render_pdf.py`](../../backend/files/render_pdf.py),
  started through `backend/core/tools.py` with the same walls as LibreOffice: a time limit, a memory limit (1 GB), a
  limit on processes, a clean environment without the server's secrets, a throwaway folder, and never an administrator
  account. PDFium is never loaded into the server itself; a test checks this.
- PDFium's form and script support is not switched on, so nothing inside the PDF runs.
- The upload check opens every page before the file is accepted. The job draws each page at 150 dots per inch and
  packs the PNG pictures into one `.zip`.
- Only what shows on the page reaches the pictures: scripts, attachments, form data and hidden details stay behind.

## Found and fixed

| # | What was tried | Before | Protection added | Ref | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | Any file that starts with `%PDF`, such as `%PDF-1.7` followed by rubbish | Accepted at upload (commit `c8dfd0b` looked only at the first bytes) | A separate program opens the PDF before it is accepted: damaged, locked, empty and over 100 pages are refused | SR-08, SR-09, AC-03, AC-05 | `test_locked_damaged_empty_and_looping_are_refused_at_upload`, `test_over_100_pages_is_refused_at_upload` |
| 2 | A list of pages that contains itself | Passed the upload check, which only read the stated page count; failed later, while drawing | The check opens every page, not only the count | SR-14, AC-05 | `test_locked_damaged_empty_and_looping_are_refused_at_upload` |
| 3 | A page of 5 by 5 metres (2.7 GB at 150 dots per inch) | Drawn smaller, but rounding took it 6,225 pixels over the 12 million limit | A small margin, so a page is never over the limit | SR-12, AC-05 | `test_a_giant_page_is_drawn_smaller` |
| 4 | Pages that do not pack small (noise): 100 of them could make about 3.6 GB of pictures | No limit on the total, and the `.zip` was built in the server's memory | 200 MB in all, stopped inside the separate program; the `.zip` is built on disk | SR-12, AC-05 | `test_pictures_too_large_in_all_give_nothing` |

## Tried and already stopped

These did **not** work on the first version either.

| What was tried | What happened |
| --- | --- |
| On opening: a script that calls an address, sends a form and opens a web page; a link over the whole page; a page-open action; a program start (`cmd.exe`); another PDF at an address; a picture kept at an address | Nothing reached the listener. The page was drawn, and the pictures hold only what shows |
| A small file with one picture of 20,000 by 20,000 pixels (1.2 GB unpacked) | Drawn in 1.6 seconds, within the memory limit |
| A PDF locked with a password | Refused at upload. Doc2All never asks for the password |
| 101 pages | Refused at upload. 100 pages were drawn in 5.8 seconds |

## What is still open

| Open point | Why it matters | Planned |
| --- | --- | --- |
| The drawing program runs under the same user as the server, with no wall around files or network except the ones above | A flaw inside PDFium would get that user's access (AC-06, partly open) | The separate runner in a container at deployment, as for LibreOffice |
| No accounts, so no owner check | Anyone using this server sees every file (AC-01, AC-02) | With the accounts |
| Only made-up PDFs were tried, most of them text | Real scans with large photos may take longer; the target is 30 seconds for 10 pages | Measure with larger made-up files during testing |
