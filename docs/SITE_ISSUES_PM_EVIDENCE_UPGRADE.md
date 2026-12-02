# Site Issues and PM evidence upgrade

Base commit: `81c3dab`. Local source changes only; no production deployment, migration or data modification. No change to the existing stored severity, deadlines, approval permissions, corrective-issue rules, checklist catalogue or photo-retention policy.

## Site Issues

Five operational triage groups sort equipment across the authorized server-side result set before pagination. Stored Critical (or legacy High) overrides equipment mapping. This is a display classification, not a new SLA or stored severity.

| Group | Default mapping |
|---|---|
| P1 | Critical/High severity, grid/GSS, HT, VCB, IDT/transformer, switchyard |
| P2 | Inverter, ACCB, ACDB, four-pole, auxiliary equipment |
| P3 | PV modules, strings, DCDB/SCB, earthing, LA, MMS |
| P4 | Module washing/cleaning, water supply/pumps, vegetation |
| P5 | Other or unmapped equipment; review required |

Priority filter is server-side. Additional equipment, assignee and deadline filters operate on loaded rows; they do not represent a full-portfolio aggregate when pagination is active. Existing ticket status is distinct from the most recent action log entry. The list displays latest work status, action count and relevant dates; expanded history retains action details, next steps and expected dates. Action summary is scoped to the authorized page and fetched in a bounded grouped/window query. Photo read errors are distinct from a successful empty gallery. Shared authenticated image viewing retains existing access controls.

## PM and washing

- Preserve all 235 checklist entries and existing stable identifiers, permissions, guidance, optional measurements and minimum of three persisted activity-linked photos. Unsaved photos do not increase the confirmed count.
- Live progress counts valid result selections and required observations/justifications. Optional checkpoint Before/After uses existing activity link, checkpoint ID, phase and slot. Existing occupied slots are not silently replaced.
- Activity details and recording form expose a lazy, paginated evidence gallery. Historical general evidence is separate from checkpoint evidence; originals are requested only through the shared private viewer. The register links to activity details, rather than embedding another gallery. Upload timestamp is displayed, not a guaranteed camera capture timestamp.
- PM portfolio matrix/cards show mutually exclusive primary status segments, with returned records and sequence locks distinguished. Approved only is counted as complete. Existing refresh behavior is retained; photo uploads invalidate relevant cached portal data. This is not a push/real-time system; cross-session live refresh is not independently certified.
- Module washing retains the existing two Before/two After slots per daily record and adds uploader/upload time and retention notices. No additional mandatory evidence policy or bucket is introduced.

## Verification

- Initial targeted baseline: 87 passed, 2 failed (existing PM portfolio scenarios).
- Intermediate broader targeted run: 177 passed, 9 failed. Eight failure cases reproduced on unchanged baseline (four existing Site Issues UI/date-range cases, two PM month-sensitive navigation cases and two legacy PM portfolio cases). The ninth, a changed source-string assertion, was fixed and retested.
- Final focused run: 11 passed, including new API triage/summary regression and existing action log tests.
- Final PM-focused run: 4 passed, including new mobile gallery/progress/checkpoint association regression and three existing responsive checklist tests.
- JavaScript syntax checks on four modified scripts, Python compilation and tracked diff whitespace checks passed.
- These are targeted runs, not certification that the full repository suite passes. Physical mobile camera and live Supabase storage/retention, cross-session updates and full desktop/mobile visual review remain to be verified in staging. The new browser gallery test mocks the API/camera, not the physical camera.

## Release gate

Review equipment priority mapping with O&M Head, particularly P1 operational equipment and P5 unmapped items. Preserve Critical override unless a separate approved business-rule change is made. Confirm whether more mandatory photographic evidence is wanted (currently optional per-checkpoint, with activity minimum unchanged). Run full suite and investigate existing failures; test real phones, role scopes and staging storage before deploying. No database migration is included. Source archive excludes Git history, virtual environment, caches and untracked local files; recreate the environment using the repository's existing dependency and setup documentation.
