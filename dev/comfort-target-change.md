# Owner comfort target change — 2026-12-02

Explicit request: lower ordinary comfort by0.3C:21.5→21.2C; keep21C minimum.
Implement one validated controller.comfort.room_target_c (default21.5 for compatibility).
Use it in ordinary price plans, comfort guard release/requests, readiness/response,
DHW eligibility, floor warm evidence and thermal battery coordination.
Preserve separate21.7C preheat ceiling, conservative21.3C coast veto, bounded floor
service, explicit schedules/off, all writer limits and900s/dual acknowledgement gates.
Restart recovery timers on target changes; do not fabricate prior recovery evidence.
Keep owner-edited dated schedules; regenerate only planner-owned dates via existing
resolver after config PUT. No parallel writer, LAN exploration or unrelated repairs.

Validate synthetic lower-target release, stale/gap evidence, cold minimum, schema
limits and plan regeneration, plus existing thermal/battery regression suites and lint.
Release through PR/CI, incremental backup with stopped existing service, fast-forward
code deployment, restart same service and narrow PUT; verify fresh plan/readback.
Rollback code/config target using backup, preserving current runtime/confirmation state.
Standing owner authorization covers implementation/release within this request.
