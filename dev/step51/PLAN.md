# Plan
## Goal
Deliver45C around06:00 and18:00 without blocking all DHW on cold room.
## Step sequence
| Step | Purpose | Status |
|---|---|---|
| S01 | Persistent demand/response model, bounded blocks and shared-price windows | DONE |
| S02 | Integration, rules/schema and synthetic replay/lifecycle tests | DONE |
| S03 | PR/CI/review, incremental offline backup, deployment/readback | PLANNED |
## Strategy and risks
Cloud-only observations learn bounded heating/cooling rates; fallback explicitly estimated. Choose cheaper earlier window only when its loss-adjusted cost beats latest start. Retain final readiness check; no all-day maintenance. Cold rooms allow30min request blocks then30min confirmed heating; stop requests at20.6C or0.2C fall in15min. Gated native restoration may lag; never promise exact temperature boundary or guaranteed water volume. No new scheduler/writer. Rollback prior release and disable tng.dhw_service.enabled; preserve private state. No LAN or old logs. Standing approval covers gates within this request.
