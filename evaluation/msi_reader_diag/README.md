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

In the original R4, the two R3 PowerShell scripts were **byte-for-byte unchanged** (Git LF), from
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

## After R4: isolate the adapter, do not re-run a full installer experiment

[The real R4 job](https://github.com/Arid-G1FT/ceo-agent-public/actions/runs/51365801045/job/158697549945)
returned RECORD_SHAPE, POWERSHELL, 80131501. That identifies the compound
width/keys/types/row-limit check or its explicit failure, not the failing
operand, and is not proof of a vendor MSI defect. R5 keeps the same fixture
creator. Its old COM reader changes **only at this guard** to observe adapted
FieldCount, explicit IDispatch property lookup, key/type count, previous rows
and observed record category. No value from a data row enters the log.
The old observation alone cannot pass the new reader.

The replacement uses the native, read-only Windows msi.dll API (no additional
tools). Each same-thread view and row is released, EOF must be 259 with no
handle, and success must contain a real record of the exact width. Null and
integer sentinels are distinct; strings must fit a bounded 512-wide-char buffer.
The test limits views to 8 rows, validates **every typed value** of the known
fixture and non-mutation of its file bytes. This small fixture limit is not a
production extraction limit or a proposed PSF catalog change.
[Fetch](https://learn.microsoft.com/en-us/windows/win32/api/msiquery/nf-msiquery-msiviewfetch),
[width](https://learn.microsoft.com/en-us/windows/win32/api/msiquery/nf-msiquery-msirecordgetfieldcount),
[IsNull](https://learn.microsoft.com/en-us/windows/win32/api/msiquery/nf-msiquery-msirecordisnull),
[integer](https://learn.microsoft.com/en-us/windows/win32/api/msiquery/nf-msiquery-msirecordgetinteger),
[string](https://learn.microsoft.com/en-us/windows/win32/api/msiquery/nf-msiquery-msirecordgetstringw).

One independently reviewed source, one new exact-hash branch, one standard
Windows job. If this reader fails, record the finite stage/table/return code
(or bounded observed width) and stop. If it passes but the original's
observation is inconclusive, report those separately and stop. A green
synthetic job still does not authorize running the full vendor job, enrolling a
host or publishing a runtime receipt. Independent code review of a separate
production-equivalent reader/qualification change must precede any such run.

R5b repair of the source review: the old primary width is saved at the actual
guard, not inferred by reading the adapter again afterward. A separate GET
catch tags an actual access exception. An all-nominal or partially unknown
primary predicate can never green the diagnostic, even if the other native
reader passes. A failed second, explicit reflection lookup is not a primary
failure. An inconsistent error/EOF with a nonzero native output handle is
always rejected; anomalous returned handles are closed without double-closing
known database or view handles.
