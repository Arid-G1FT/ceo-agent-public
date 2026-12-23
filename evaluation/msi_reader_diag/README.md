# R3 native reader isolation (diagnostic only)

The prior public Windows run 51363810505/job 158690694341 stopped before any
vendor payload. It proved only that the PowerShell child returned a nonzero
exit code. No more full-qualification retries based on that output.

A separate first-owner push in a diagnostic-only namespace starts one
standard ephemeral public Windows runner (5-minute cap, 30-second native
child, read-only repository). No action or script installs a tool, downloads
a vendor payload, calls WinTrust, uploads an artifact, or changes enrollment.
There is one read-only GitHub metadata call before fixed-source checkout.
The public log carries only a fixed stage/exception category and 8-hex-digit
HRESULT on recognized error (outer error codes when there is no valid
envelope), or exact successful synthetic data validation. Do not feed
exception text, a saved MSI, environment dumps or arbitrary files to it.

The two R3 PowerShell scripts are **byte-for-byte unchanged** (Git LF), from
a741923d30d352bab4b9e14ff457fc8c957d82fa. The exclusive fixture has four
tiny ASCII IDTs and no custom actions or executable payload. Final validation
checks all columns and rows, their null/integer/string types, exact directory
identities and ordered media intervals. Passing is *not* evidence about any
PSF package, signature, installed interpreter, DSH enrollment or product.
If it fails, use the first pinned source stage and sanitized HRESULT; an
unknown frame/nonzero child with no envelope remains inconclusive. Even a
passing synthetic reader only permits planning the separately authorized
vendor experiment, never triggering it.

References: Microsoft [OpenDatabase](https://learn.microsoft.com/en-us/windows/win32/msi/installer-opendatabase)
(create=3, read-only=0), [Database.Import](https://learn.microsoft.com/en-us/windows/win32/msi/database-import)
(folder and leaf), [ASCII IDT headers/types](https://learn.microsoft.com/en-us/windows/win32/msi/archive-file-format),
[IsNull](https://learn.microsoft.com/en-us/windows/win32/msi/record-isnull) and
[IntegerData](https://learn.microsoft.com/en-us/windows/win32/msi/record-integerdata)
(indexed automation properties). None identifies the cause of the earlier
silent exit on its own.
