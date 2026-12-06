# §3 Self-check before review

Part of the proofmark workflow ([SKILL.md](SKILL.md)).

For every class in `selfcheck.classes` that applies to the diff, answer `CLEAR file:line`, `FIXED` or `N/A (why)`.
Reviewers sweep the same list. A11Y and DESIGN apply only when the project sets `ui.paths`. The rules file may add
project-specific checks to any class, and `selfcheck.notes` gives one sentence per class saying what the class means
in this project: `self_check` returns it for each class that applies, and briefs add it to the class's check. `self_check` scans the paths and added lines that `selfcheck.paths` and
`selfcheck.lines` give, or generic ones where they give none.

| Id | Class | Check |
|---|---|---|
| ACC | Access | Every entry point (route, command, handler, job) checks who is calling and grants the least role that needs it. A resource the caller may not see reads as not found, not as forbidden. Links, tokens and keys handed out are scoped to one resource and revocable. |
| ENC | At rest and in logs | Data the rules call sensitive is protected on disk and in the database as they require. Nothing sensitive in logs, errors or URLs. Each log records only what it was designed to record. |
| IN | Untrusted input | Uploads, imports, request bodies, files and payloads from other systems: size cap before read, unsafe paths and archives refused, one parser per input, a malformed input gives a warning (never a crash, a 500 or a half-finished import), stable source keys. |
| OUT | Output | Each output escaped for its format: HTML, SQL, shell, CSV, PDF text, log lines, filenames in headers. |
| NET | Outside requests | Only through the project's one place for them, and only when enabled. Credentials never follow a redirect to another host. A request that timed out after it was sent has an unknown outcome and is never sent again. |
| CFG | Settings | Two reasonable settings must not combine to bypass ACC, NET or ENC; derive the pairs from the guard conditions in the code. A missing or unreadable setting means refusal, not a default that opens something. Know which wins: the settings file or the default. |
| FAIL | Fail closed | An exception, empty list or bad parse ends in refusal or nothing written. "Done" is shown only after the write succeeded. Every new broad `except`, `or default` and `pass` either refuses or says beside it why carrying on is safe. |
| DATA | Data safety | Delete and undo reach every copy (raw files, caches, exports, backups). Ids never reused. State recorded only after the action. An interrupted background job leaves nothing behind. |
| A11Y | Accessibility | Only when the project sets `ui.paths`. Focus kept and visible, spoken name contains the visible text, changes announced, works at each `ui.viewports` width, and `ui.a11y_check` passes (a check by hand when it is empty). |
| DESIGN | Interface | Only when the project sets `ui.paths`. Pages that change: the checks in [design-review.md](design-review.md). |
| DOC | Words | Docs (`docs.paths`), help text and the changelog say what the code does today. |
| TEST | Tests bite | A negative case, an assertion that something was collected, revert proof for a fix or test-first for a feature ([verify.md](verify.md)), and coverage not below its baseline when the project sets `coverage.command`. A new test file is run by CI: check that `tests.run_all`, or the workflow under `ci.paths` that runs the tests, picks it up when it lists files by name. Diffs in `tests.property_paths` (by default parsers, importers, uploads and normalisers; "" turns it off) get one property-style test: never raises (a warning instead), the same twice, or read back unchanged. |
