# Floor-check restoration repair

Owner requested immediate permanent repair on 2026-12-26. Standing owner authorization covers implementation and deployment.

A cloud thermostat can report a lower setting while a newer ordinary thermostat request has completed its confirmation gate. Exact matching can leave an older higher floor request in restoring indefinitely. Do not treat command acknowledgement as matching target readback.

Retire the old cycle only when either the ordinary readback matches, or a fresh thermostat read after a newer confirmed ordinary request proves the higher temporary request no longer applies. The latter requires both gates clear, both cloud pending flags false, a posted request after restoration began, its requested target matching the current common plan, and a measured target lower than that plan and the old service request. Record superseded rather than restored and keep the target mismatch visible. No timer expiry, gate reset, new writer, speculative decoder change or direct LAN TNG access.

Regression: persisted stale cycle can retire and rearm after the usual idle hour; missing/stale/mismatching evidence, pending commands and a still-high service target cannot retire it. Existing floor/adapter tests retain 900s, exclusive DHW and duration guards. Validate locally and in CI. Incremental backup before deployment; rollback is the previous release, preserving configuration and runtime evidence.
