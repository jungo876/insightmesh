---
title: Engineering On-Call Runbook
category: engineering
owner: Platform Reliability
version: 7.3
effective: 2026-06-01
---

# Engineering On-Call Runbook

## Rotation

- Primary and secondary on-call rotate **weekly**.
- Handoff happens every **Monday at 10:00 IST** with a 15-minute sync covering open incidents.
- Engineers are compensated with one day of time-off-in-lieu per on-call week.

## Paging expectations

- Acknowledge a page within **5 minutes**.
- If the primary does not acknowledge within 5 minutes, the page escalates to the secondary; after
  15 minutes it escalates to the engineering manager.

## Incident workflow

1. Acknowledge and open an incident channel named `#inc-<date>-<short-name>`.
2. Assign an incident commander (IC); the IC owns communication, not debugging.
3. Post a status-page update within 20 minutes for any customer-facing outage.
4. Link the incident to the related customer tickets in the helpdesk so Support can respond.
5. After resolution, file the postmortem (see the Security Incident Response Policy for security cases).

## Useful dashboards

- Service health overview, ingestion lag, and error budget burn are on the reliability dashboard.
