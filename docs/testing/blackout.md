# Security testing: Black out

Method: first make the piece work, then attack it with harmless trick files, add protections, and attack it again.
Tested on 14 December 2026 on Windows 11 with PDFium (pypdfium2 5.15.2) and Django 5.2. All personal details in the
trick files are made up (`MADE_UP_ID`, `MADE_UP_PHONE`, `MADE_UP_EMAIL` in
[`backend/files/attacks.py`](../../backend/files/attacks.py)).

The attacks are repeated as automated tests in [`backend/files/test_security.py`](../../backend/files/test_security.py)
(`BlackoutTests`).

## How it is built

- A separate program, [`backend/files/blackout.py`](../../backend/files/blackout.py), started through
  `backend/core/tools.py` with the usual walls, finds **ID numbers** (16 digits), **phone numbers** and **emails**
  (FR-06). Two ways of writing the same detail (spaces, dashes, capitals) are one match.
- **The values are shown to the owner only.** `GET /api/files/{id}/matches` returns them in its answer, which is never
  cached. They are not saved in the database, the report, the audit line or the log. The job keeps only the numbers
  of the chosen matches (`m1`, `m2` ...), and the program finds them again from the original file, so no value is
  ever passed to it.
- **Word and PowerPoint:** the text is replaced in every part of the file: in the body, also when a detail is split
  over several pieces of formatting, and in links, comments, notes and document details.
- **PDF:** each page is drawn as a picture, the details are covered with black on the picture, and a new PDF is made
  of the pictures only. No text is left under the black, so nothing can be copied out of it (SR-16).
- **Searched again.** The result is searched in its text and in the raw bytes of every part. If a chosen detail is
  still there, the job gives nothing back and the report says so.
- Order when combined: clean, then black out, then convert.

## Found and fixed

| # | What was tried | Before | Protection added | Ref | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | 50,000 letters with no `@`, or `a.a.a.a...` after an `@` | The email search took 55 seconds for 50 KB: a 20 MB file could hold a program until its time limit, every time | Every part of the email pattern has a most length, as real addresses do. 1 MB of the same text now takes under 1 second | AC-05, AC-09 | (timed by hand; see below) |
| 2 | A PDF with boxes drawn over each character | Gaps between the boxes showed how many words a detail had | One box for each line of a detail | SR-16 | `test_a_pdf_keeps_no_text_under_the_black` (visual check by hand) |

## Tried, and held

| # | What was tried | Result | Ref | Test |
| --- | --- | --- | --- | --- |
| 1 | An ID split over three pieces of formatting, an email also in a `mailto:` link and in the document details | All removed, 5 places; a phone the owner kept stays | SR-16 | `test_word_details_are_removed_even_when_split_in_a_link_and_in_the_details` |
| 2 | A chosen phone also inside an embedded part that no text reader opens | Found when searching again: nothing is given back | SR-16 | `test_a_detail_that_cannot_be_reached_gives_nothing_back` |
| 3 | Clean and black out together, where cleaning changes the file first | The numbers still point at what the owner saw | SR-16 | `test_with_clean_the_numbers_still_point_at_what_the_owner_saw` |
| 4 | The values in the database, the audit lines and the cache | Not there; the answer is `no-store` | SR-19 | `test_the_details_are_found_and_shown_to_the_owner_only_in_the_answer` |
| 5 | Choices that are not match numbers (`../m1`, `m0`, numbers, 201 items), black out on a picture | Refused | SR-10 | `test_bad_choices_are_refused` |
| 6 | An email split over two pieces on a PowerPoint slide | Removed; the slides still convert | SR-16 | (by hand) |

## Open points

| What | Effect | When |
| --- | --- | --- |
| Names and addresses are not found | The owner must check the file; FR-06 asks for IDs, emails and phones only | A later version |
| Text inside a picture (a scanned ID card in a PDF or Word file) is not searched | It stays | A later version could read pictures first |
| A blacked-out PDF holds pictures only | Its text can no longer be selected or searched | Wanted: it is what makes the black real |
| Pictures and other files inside a Word or PowerPoint file are not searched for text | Caught when searching again only if the detail is written as plain text | Use Clean as well, which removes attached files |
