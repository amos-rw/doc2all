# Security testing: clean

Method: first make the piece work, then attack it with harmless trick files, add protections, and attack it again.
Tested on 14 December 2026 on Windows 11 with Django 5.2 and LibreOffice 26.8.3. The trick files are built by
[`backend/files/attacks.py`](../../backend/files/attacks.py); every name and word in them is made up.

The attacks are repeated as automated tests in [`backend/files/test_security.py`](../../backend/files/test_security.py)
(`CleanTests`).

**Done: Word and PowerPoint, pictures (PNG, JPG) and PDF.**

## How it is built

- A copy is looked into and cleaned by a **separate program**, [`backend/files/clean_office.py`](../../backend/files/clean_office.py),
  started through `backend/core/tools.py` with a time limit, a memory limit, a clean environment and a throwaway
  folder. It never touches the database; it gets a copy and prints counts.
- The check screen shows **counts only**. Names, comments and other values are never shown or saved (SR-19).
- The groups follow the design (SR-15):

| Group | What it holds | Rule |
| --- | --- | --- |
| Runs by itself or reaches outside | Macros, controls, outside links, fetching fields, parts nothing uses | Always removed, whatever the request says |
| Attached files and objects | Embedded files, spreadsheets behind charts, attached documents | Removed unless kept; kept means never "All clear" |
| Who made the file | Author, last editor, company, manager, custom properties, document variables, custom data | The user's choice |
| Edit history | Tracked changes (accepted), edit marks | The user's choice |
| Comments | Comments and their authors | The user's choice, kept unless switched on |
| Hidden text, or hidden slides and speaker notes | Text marked hidden directly or by a style; hidden slides; notes | The user's choice |
| Preview picture | The small picture of the first page | The user's choice |

- Text that shows is never changed, so code written as text stays as it is. Removing tracked changes accepts them, so
  the text reads as the changes made it.
- After cleaning, the result is **scanned again**. If anything that should be gone is still there, nothing is given
  back and the report says "Be careful".
- Clean and convert together: the PDF is made from the clean copy.

## Found and fixed

| # | What was tried | Before | Protection added | Ref | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | A macro stored under the name of a picture (`word/media/picture.png`), recognisable only by its link type | Not found, left in the clean file | Macros and controls are found by their link type as well as by their name | SR-15, AC-06 | `test_a_macro_under_another_name_is_found_and_removed` |
| 2 | Parts that nothing in the file points to, carrying text | Left in the clean file | Every part that nothing uses is removed, always. Office never shows them, so nothing visible changes | SR-15 | `test_parts_that_nothing_uses_are_always_removed` |
| 3 | A JPEG whose basic header block (JFIF, always kept) was padded with text | The text stayed | Only the standard 14 bytes are kept; its small preview goes with the camera details; anything more always goes. Same for the Adobe colour block (12 bytes) | SR-15 | `test_padding_inside_blocks_that_are_kept` |
| 4 | A PNG block of fixed size (pixel size, 9 bytes) made longer to carry text | The text stayed | A block of fixed size with another size is removed; a wrong header makes the file refused | SR-15 | `test_padding_inside_blocks_that_are_kept` |

| 5 | A PDF bookmark whose action is a script (also inside another bookmark, and in a loop) | Not counted, and the script stayed | Every bookmark is visited once; a script or outside action in it is removed | SR-15, AC-06 | `test_a_script_in_a_bookmark_is_removed` |
| 6 | A PDF whose removed parts (attached file, preview, form data, XMP) are still written because objects were copied before the removal | The removed content stayed in the bytes | The clean PDF is written a second time from a fresh reading, so only what the pages use is copied | SR-15 | `test_everything_removed_the_page_and_its_web_link_stay` |

## PDF

- A separate program, [`backend/files/clean_pdf.py`](../../backend/files/clean_pdf.py) (pypdf), writes the file again
  from the start. **Always removed:** scripts (document, page, field, mark, bookmark and opening actions), forms of the
  XFA kind, media, outside actions (start a program, send a form, open another file), and **earlier versions** kept at
  the end of the file. A web link the reader may click stays.
- **Removed unless kept:** attached files. **The user's choice:** document details and XMP data, comments and marks
  (kept unless asked), page previews.
- **Hidden layers cannot be taken out** of a PDF. They are counted, the report says so, and the outcome is never
  "All clear". Convert to images keeps only what shows.

## Pictures

- A separate program, [`backend/files/clean_picture.py`](../../backend/files/clean_picture.py), reads the picture as a
  list of blocks and **never decodes it**. The blocks that draw the picture are copied byte for byte: a cleaned picture
  looks exactly the same, and a picture with nothing hidden comes back identical.
- Two groups: **hidden data that does not belong** (unknown blocks, anything after the end of the picture) is always
  removed; **camera, date, place and notes** (EXIF with its preview, XMP, IPTC, comments, PNG text blocks) is the
  user's choice. The check says when the details hold a location, without showing it.
- Tried and stopped: a whole file hidden after the end of a JPEG and a PNG (removed); a PNG that says it is
  100,000 by 100,000 pixels (read in a moment, never unpacked); a cut JPEG, a block with a false length, a PNG with a
  wrong check value or no end (refused as damaged).

## Tried and already stopped

| What was tried | What happened |
| --- | --- |
| Asking to keep "Runs by itself" (`keep: ["active"]`) | Ignored: the macro and the outside link were removed anyway |
| A file with one of everything (macro, outside template, attached object, author and company, custom properties, document variable, tracked insertion and deletion, comment, hidden text, preview) | All removed; the deleted text is gone and the inserted text stays; LibreOffice still opens the file |
| Text hidden by a style, not directly | Found and removed |
| A hidden slide with speaker notes, a comment and an attached spreadsheet in PowerPoint | All removed; the list of slides stays valid |
| Broken XML inside a valid package | Refused with a plain message; no file content in the answer |
| 3 checks in a row with a limit of 2 | The third refused (60 an hour by default) |
| Clean and convert | The PDF holds none of the removed text and no author |

## What is still open

| Open point | Why it matters | Planned |
| --- | --- | --- |
| Clean files were opened with LibreOffice, not with Microsoft Word or PowerPoint | Word is stricter about the parts of a file | Open the clean samples in Word during testing |
| Text made invisible by colour (white on white) or a tiny size is not found | It can still be read by copying | Look at with black out, which reads the text |
| PDF text hidden by colour, size or position (white text, text off the page, text under a picture) is not found | It stays in the clean PDF | Black out reads the text; Convert to images keeps only what shows |
| A colour profile (ICC) in a picture is kept, and it can hold short texts | Removing it would change the colours | Look at the profile's text when black out reads pictures |
| Data hidden in the picture itself (in its pixels) is not found | Only decoding and redrawing would remove it, which changes the picture | Not planned: the report says only what was checked |
| The cleaning program runs as the server's user | A flaw in Python's XML reader would get that user's access | The separate runner in a container at deployment |
| Converting after cleaning still makes the LibreOffice copy in the server process (`neutralize.py`) | It reads our own clean copy, but in the server | Move it into the cleaning program |
