---
name: assert-flash-only-text
description: Upload tests must assert wording found only in the flash message; the upload page's own text already says "PDF" and "column headings"
metadata:
  type: feedback
---

For upload error cases, assert wording that appears only in the error (for example "find the Date", "damaged"), not "PDF" or "column headings".

**Why:** `upload_statement.html` prints those words in its field label and help note, so such assertions pass with no error at all (seen in spec 10 tests, 2026-12-26).

**How to apply:** for any page with static help text, check the expected substring is absent from a plain GET before relying on it.
