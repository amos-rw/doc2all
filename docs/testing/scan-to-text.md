# Security testing: Scan to text

Method: first make the piece work, then attack it with harmless trick files, add protections, and attack it again.
Tested on 14 December 2026 on Windows 11 with Tesseract (English and French) and Django 5.2. The trick files are built
by [`backend/files/attacks.py`](../../backend/files/attacks.py).

The attacks are repeated as automated tests in [`backend/files/test_security.py`](../../backend/files/test_security.py)
(`ScanTests`).

## How it is built

- The text is read **on our server** by Tesseract, started only through `backend/core/tools.py` (`read_text`), with
  the same walls as the other programs: a time limit, a memory limit, a clean environment and a throwaway folder.
- **A picture is cleaned before it is read.** Tesseract gets a copy made of only the blocks that draw the picture:
  camera details, unknown blocks and data hidden after the picture are left out. The size in the picture's header is
  checked first; a picture over 40 million pixels is refused before anything draws it.
- **A PDF is drawn by the separate PDF program** (200 dots per inch), never opened by Tesseract or by the server. A PDF
  over 20 pages is refused before its pages are drawn.
- The result is a plain text file (`name-text.txt`, served as `text/plain`). The text is never saved in the database,
  in the report or in the audit lines.
- **Scan to text is done on its own**, because it gives back text and nothing else. The screen and the server both
  follow this rule.
- **No outside service.** Reading with an outside service needs the user's consent for each file (SR-17) and a key on
  the server. It is not set up, so the screen shows it as not available and the server refuses it.

## Tried, and held

| # | What was tried | Result | Ref | Test |
| --- | --- | --- | --- | --- |
| 1 | A PNG page with text, and a text block `DETAILS-SECRET` hidden inside the picture file | The page text is read, the hidden block is not | SR-15, SR-17 | `test_a_picture_is_read_and_its_hidden_blocks_are_not` |
| 2 | A small PNG whose header says 30,000 x 30,000 pixels | Refused before Tesseract starts | AC-05 | `test_a_picture_too_large_to_read_is_refused_before_it_is_drawn` |
| 3 | A PDF of 21 pages | Refused before its pages are drawn | AC-05 | `test_a_long_pdf_is_refused_before_its_pages_are_drawn` |
| 4 | Scan asked together with clean, and the outside service asked without one being set up | Both refused with a clear message; no job made | SR-17 | `test_scan_is_done_on_its_own_and_never_outside` |

## Found and fixed

| # | What was tried | Before | Protection added | Ref |
| --- | --- | --- | --- | --- |
| 1 | The screen's first choice for a picture was "scan and clean" together | One job would have two results, and the report could only give one | Scan is done on its own: choosing it clears the other choices, and the server refuses a mix | SR-17 |

## Open points

| What | Effect | When |
| --- | --- | --- |
| Reading with an outside service | Messy scans read less well | Only if a service is chosen; it needs consent per file |
| Text hidden in a picture by the person who made it (tiny or pale text) | It is read like any other text: this is wanted | None |
| A scanned PDF that also has a text layer | The text layer is not used; the drawn page is read | None |
