# Thermostat half-degree setpoints

Owner request: make the supported0.5 C room step permanent and update HEC. Standing owner approval covers implementation and deployment. This SMALL repair preserves the existing sole planner/transport and900 s false→true→false guards.

Evidence: owner panel remained21.0 C after21.4 C request despite HTTP acceptance; manual21.5 C was independently visible in cloud and owner observed circulation/heating start. Native web buttons increment/decrement0.5 C. This is a conservative operational rule, not a claim about all firmware precision. No test commands or LAN investigation.

Implement central bounded quantization, reject newly changed unsupported configuration, preserve unchanged historical/manual schedules and their hashes. Normalize generated targets and legacy execution; preheat21.7 cap yields21.5, coast21.2 yields21.0 with unchanged vetoes. Floor request remains above measured room and at most+0.5/max24; restore legacy fractional active cycles. Keep measured sensor precision, DHW/exclusivity/water42 limits. UI numeric fields advertise0.5; HTTP/flags and matching native readback remain distinct.

Validate quantizer bounds, API saves/legacy preservation, generated schedules/ownership, recovery evidence, floor timing/restoration and native writer900 s/confirmation. Run focused pytest/Ruff and safe mock UI test; require PR CI before merge. Incremental stopped-service backup, deploy only merged commit, restart existing service and verify root/version/readers/native target. Do not copy full history or alter private config/runtime files. Rollback: stop same service, switch previous tracked revision, start; retain private config and preserved guard state.
