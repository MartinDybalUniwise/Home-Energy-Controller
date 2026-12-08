# Owner-requested bounded DHW priority

Owner request 2026-12-08: heat DHW immediately for one hour despite persistent cold-room veto. Standing AGENTS approval applies to implementation and deployment.

Small change: sole ThermalPlanner accepts an explicit owner_boiler_priority in current-date operation override (aware ISO start/end, positive duration<=3600s, finite target30..55C). Active interval takes priority over comfort veto without clearing its persisted observations. Invalid/expired/future/other-date requests fail closed; boiler disabled, writes disabled and explicit off remain authoritative. Original TNG transports,900s acknowledgement gates and floor exclusivity remain. After expiry resume current plan; native restoration requires live service/cloud and may lag through guards. No new scheduler or writer.

Validate synthetic lifecycle/cold room/expiry/invalid limits/off/disabled; existing comfort/recovery tests; lint. Review diff and CI before merge, incremental offline backup before deployment; preserve private config/runtime. Rollback previous code revision and remove only the owner priority key through config API if needed. No telemetry or secrets committed.
