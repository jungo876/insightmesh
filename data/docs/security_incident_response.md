---
title: Security Incident Response Policy
category: security
owner: Office of the CISO
version: 5.0
effective: 2026-01-20
---

# Security Incident Response Policy

## Severity levels

| Severity | Definition                                                            | Internal notification |
|----------|-----------------------------------------------------------------------|-----------------------|
| SEV1     | Confirmed breach of customer data or active attacker in production    | CISO within **15 minutes** |
| SEV2     | Suspected breach, critical vulnerability exploitable in production    | Security on-call within 1 hour |
| SEV3     | Contained incident, no customer data affected                         | Next business day |
| SEV4     | Policy violation or low-risk finding                                  | Weekly security review |

## Response steps

1. **Detect & triage** — the security on-call engineer confirms severity.
2. **Contain** — isolate affected systems, rotate exposed credentials.
3. **Eradicate & recover** — remove the root cause and restore service from known-good state.
4. **Notify** — for any incident involving personal data, affected customers and the relevant
   regulators must be notified **within 72 hours** of confirmation (GDPR Art. 33).
5. **Postmortem** — a blameless postmortem must be published internally **within 5 business days**
   of resolution for every SEV1 and SEV2.

## Evidence handling

Logs and forensic images related to a SEV1 or SEV2 are preserved for 2 years, overriding the standard
data retention schedule.

## Contacts

The security on-call rotation is reachable through the #sec-oncall channel and the incident pager.
