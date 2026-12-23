# PSF 3.14.11 Windows direct CPython: one controlled compatibility experiment

**Not an installer, generic CI, release, enrollment, or owner decision.** Public, disposable standard GitHub-hosted Windows x64 only. It never starts DSH, a provider, an owner UI, a production DB, an MSI install/custom action or an account-registration API. A failed precondition or test makes the job red without publishing a stale/partial receipt. Even a green job only produces `REVIEW_REQUIRED / HOSTED_EXTRACTED_DIRECT_ONLY`. Use no private environment, secrets, or self-hosted runner. No workflow_dispatch. The source commit must already be independently reviewed and available for GitHub to check out. Only the owner may authorize the unique `ops/psf-qualify-31411/<exact-workflow-sha>` new branch for this experiment. Never repurpose an old SHA or rerun a failed job.

## Trust inputs and limits

- [PSF release 3.14.11](https://www.python.org/downloads/release/python-31411/) and its [release directory](https://www.python.org/ftp/python/3.14.11/): x64 classic/GIL installer's fixed SHA-256 and 33,396,784 bytes, not an embeddable/Store/Conda runtime. Detached .sigstore 6,942 bytes is verified against the actual installer with [PSF's registered 3.14 identity and issuer](https://www.python.org/downloads/metadata/sigstore/), using fixed [Cosign v3.1.7](https://github.com/sigstore/cosign/releases/tag/v3.1.7), asset SHA/size from its official GitHub release. No keys or roots are imported from the proposed runtime. Verification uses Cosign's production trust/TUF policy. No offline-only bypass, ignoring transparency log, or insecure-ignore options.
- [PSF's documented Windows publisher](https://www.python.org/downloads/): code signing and TSA independently chain to OS system trust at Windows' linked, verified timestamp. WinVerifyTrust file choice with retained policy state and online revocation excluding roots; match OS signer/countersigner DER to Get-AuthenticodeSignature. SignTool verifies all embedded signatures with timestamp warnings fatal. The published authority shorthand resolves to [Microsoft Identity Verification Root Certificate Authority 2020](https://learn.microsoft.com/en-us/azure/artifact-signing/concept-trust-models); its exact SHA-256 is fixed to the [Microsoft PKI audit appendix](https://www.microsoft.com/pkiops/docs/Content/seals/microsoft%20pki%20acs%20wtcs%20br%20indp%20acct%20opinion%20and%20mgmt%20assertion%20june%202023%20-%20final.pdf). Exact subject/authority and SHA256 hashes of native leaf certificates and roots retained. Online policy can use valid Windows caches; not a guarantee of a new network query for every certificate. No `Ignore*` X509 time/revocation flags. Do not invent a timestamp from PE headers. Unsupported policy/provider ⇒ no result.
- [WiX 3.14.1 release](https://github.com/wixtoolset/wix3/releases/tag/wix3141rtm), portable ZIP and asset byte count from vendor; historical GitHub metadata has **no publisher ZIP digest**. SHA256 independently published in [Tauri's tool bootstrap](https://github.com/tauri-apps/tauri/blob/3da58562fd5bf671610d2d71d169665b44710498/crates/tauri-bundler/src/bundle/windows/msi/mod.rs); distinct from PSF's Sigstore-attested installer. WiX is a separate reviewed tool trust decision, not a PSF-signed package. [CPython's recipe](https://github.com/python/cpython/blob/v3.14.11/Tools/msi/get_externals.bat) selects wix-314. Stop rather than relaxing an unexpected mismatch or tool availability. Core file IDs, names, component/path/size and embedded-only media come from Windows Installer's read-only database API. WiX dark extracts only data; no installer, msiexec installation, optional online payload, action, or registry modification. Limit to all persisted **File-table payloads in core.msi, exe.msi, lib.msi**. Every decompressed CAB file must map once to the reviewed install root, twice from the original signed bundle; hash both complete trees and check the runtime hasn't changed after the smoke. An unsupported file layout/component is a red test, not a reason to ignore it. The standard Windows image and OS DLLs are the ambient trust base, not part of PSF's manifest.
- `wheels.json`: complete 25-wheel closure for the current 7 repository/CI roots on standard CPython 3.14.11 win_amd64, selected including Windows-specific markers. Versions, PyPI file URLs, length and SHA256 are all fixed. The exact compatible wheels, including native pydantic-core/psutil, are a **different trust layer** (PyPI distribution hashes, not PSF's signature nor a code audit). Only verify-and-copy importable wheel members; no linked files, build hooks, sdists, pip resolution, entry-point execution, or startup .pth. Any wheel needing .data relocation or unrecognized paths fails. Recheck the installed dependency declarations using the real target environment, including version markers. No promise of the full pip/console-scripts, development headers, Tcl/Tk, or free-threaded feature profile.
- Actual production code checks a fresh allocated child identity, start time, original pipe/PID, physical file and two loopback listeners; negative wrong ports must fail. The ephemeral DB has the actual hosted account as file owner and a protected single-account DACL at creation (the merged PR30 fixture rechecks both at exit, never mutating an existing file); the live child holds the DB file and a read-only SQLite connection and checks the expected project. No fake process ID, DPAPI output, owner-approved receipt or preexisting state. For a headless test the registry is confined to a scratch dir and **only file/account ownership** is checked with interactive=False; when headless default discovery must still deny. This is not human presence or Windows Hello. Separate existing real Windows test must lock the executable/script, neither skipped nor deselected. Real owner business, application full suite, user installation and existing D:/Anaconda are **not tested**. Prior 3.12 venv redirector remains untouched, and R2 enrollment does not support venv enrollment. Owner consent, catalog, release and deployment stay separate.
- Result artifact: one closed JSON, <=4KiB exact fields, no raw log/path/package/wheel or filesystem inventory, current run/head/source,digests and counts only. Zero grants, workorders, roles, provider events, or paid requests. No branch protection or publication changed. Later compare key/digest/full-tree identities independently; matching hashes of two files is not proof of a whole external installation. No permission to install anything on user Windows.

Run the portable behavioral checks with `python -m pytest -q evaluation/psf314/test_offline.py` and separately review the exact workflow. These cannot establish the Windows WinTrust policy outcome, WiX behavior, .NET interop, CPython binary compatibility, wheel imports or product efficacy; those require the reviewed native job. Do not run this workload on a user's computer. If review or execution reveals an unsupported fixture/the product needs modification, report the specific gap and keep all authority closed.

### After the first real Windows attempt

[Run 51360119819](https://github.com/Arid-G1FT/ceo-agent-public/actions/runs/51360119819/job/158677879306) failed while decoding the first Media table. It left **no qualification receipt**. Its Python stack shows a null *row* in the old JSON shape, not that a particular real PSF Cabinet column or payload is null. The old PowerShell stream did not discard the returned values of COM Execute and Close. Do not infer the origin of that exact null without direct evidence. The fixed core/exe/lib WiX sources declare compressed packages and embedded cabinets ([CPython](https://github.com/python/cpython/blob/v3.14.11/Tools/msi/core/core.wxs)); [WiX 3.14.1](https://github.com/wixtoolset/wix3/blob/wix3141rtm/src/tools/wix/AutoMediaAssigner.cs) normally generates named embedded media for compressed files, not a blank placeholder for them.

The new one-shot probe first generates a tiny inert MSI-table fixture **inside its own new hosted scratch directory** and checks the real Windows COM → JSON → Python boundary. The reader calls [Record.IsNull](https://learn.microsoft.com/en-us/windows/win32/msi/record-isnull), checks FieldCount and explicitly materializes and counts typed row objects. Absent/malformed rows are errors. Only an actual nullable Cabinet **field** in an interval covering no persisted files may be empty: [Microsoft Media](https://learn.microsoft.com/en-us/windows/win32/msi/media-table) assigns File.Sequence greater than the previous and at most the present LastSequence. Refuse ambiguous, external, loose or unassigned files, duplicate sequences or media identities, and unsupported ordering. The original signed package, repeated physical extraction, exact member-set/size/hash, runtime and no-authority requirements remain separate and unchanged. The fixture is neither part of the real runtime nor an acceptance receipt.

### Fixed native reader and later full qualification

[The data-only Windows diagnostic](https://github.com/Arid-G1FT/ceo-agent-public/actions/runs/51368374011/job/158706465538)
on 79498b5 showed the old adapted `Record.FieldCount` was null on the first
Directory COM record; a separate explicit property lookup returned 3, matching
the three projected columns. The replacement Windows Installer C API read
all four synthetic tables and exact typed data. This proved the reader only,
not the advertised compatibility of a PSF installation or runtime.

This separate qualification first creates the identical inert fixture and
reads it through System32 msi.dll before any vendor download. The COM **reader**
is removed, not retained as a fallback. We copy the tested R5b C ABI binding,
record/null/string/integer handling and resource lifetime; the package profile
uses the same per-table bounds already required by paths() (the isolated fixture
still allows at most eight rows per table). The selected embedded package is
regular, read-only, under the bounded extraction tree and rehashed after
reading; the 4,000,000-byte serialized table cap is retained. All existing
mandatory package signatures, timestamp/revocation checks, two physical extractions,
CAB-member comparison, native runtime smoke and no-authority gates continue
unchanged. No MSI install/custom actions, no user device, no automatic
enrollment/catalog/publication. A candidate or passing fixture is not full
qualification. On failure record the stage and stop: no automatic reruns.

### R6 stopped at runtime; R7 is a diagnostic, not a qualification

[The R6 job](https://github.com/Arid-G1FT/ceo-agent-public/actions/runs/51369791276/job/158711368333)
got past the original signature/read/reconstruction gates, matched the two
trees, and launched a process whose exit was nonzero. The script discarded
its return code and stderr. There was no sealed report. The source alone
cannot tell whether the Windows loader, stdlib, locked dependencies,
private-fixture creation, native-module gate or retained receiver failed.
The private fixture is entered **before** runtime() checks its imports.
Do not infer an absent DLL, broken signature or completed installation.

R7 uses a separate, one-shot diagnostic namespace. No installation, model,
public artifact, permissions, owner prompt or registration. On a new hosted
machine, reproducing the *same extracted layout* requires redoing the same
prior verification and two reconstructions; there is no surviving R6
runtime to inspect. A single cheap `-I -B -c` probe reports interpreter entry,
core imports, native stdlib imports and prefix identity. Then one real witness
attempt reports ordered parent/receiver stages, the Windows process return
code as eight hex digits, and only fixed-category exception/module/OS codes.
Raw stderr, command output, paths, keys, URLs, local identifiers, environment
and source SQL are never reported. A last-entered stage is not a diagnosis of
all failures inside it. If nothing usable is observed, record an inconclusive
result and stop. A successful diagnostic **does not run the separate pytest
qualification node or publish any qualification receipt**. Re-evaluate an
operator-approved official installer on an isolated machine rather than
repeat inconclusive tests; its result is not the extracted profile's result.
