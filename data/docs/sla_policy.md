---
title: Customer SLA & Service Credit Policy
category: customer
owner: Customer Success
version: 4.1
effective: 2026-01-01
---

# Customer SLA & Service Credit Policy

This policy defines the service levels Quillon Systems commits to for each subscription plan, and the
service credits customers are entitled to when we miss them. It applies to all contracts signed or
renewed on or after 1 January 2026.

## Uptime commitments

| Plan       | Monthly uptime commitment |
|------------|---------------------------|
| Starter    | 99.5% (best effort, no credits) |
| Growth     | 99.9%                     |
| Enterprise | 99.95%                    |

Uptime is measured per calendar month by the external status monitor and excludes scheduled
maintenance announced at least 72 hours in advance.

## Support first-response targets

First response is the time between ticket creation and the first human (non-automated) reply.

| Priority | Starter              | Growth     | Enterprise  |
|----------|----------------------|------------|-------------|
| P1       | Next business day    | 2 hours    | 30 minutes  |
| P2       | 2 business days      | 8 hours    | 4 hours     |
| P3       | 3 business days      | 2 business days | 1 business day |
| P4       | Best effort          | Best effort | 3 business days |

P1 means a production outage or data unavailability affecting most users with no workaround.

## Service credits — Enterprise plan

- **Missed P1 first-response target:** a credit of **5% of the monthly subscription fee per breached
  P1 ticket**.
- **Uptime below 99.95%:** credit of 10% of the monthly fee.
- **Uptime below 99.0%:** credit of 25% of the monthly fee.
- Total service credits are **capped at 25% of the monthly fee** in any calendar month.

## Service credits — Growth plan

- Uptime below 99.9%: credit of 5% of the monthly fee.
- Missed support response targets do **not** earn credits on the Growth plan.

## Service credits — Starter plan

Starter plans are not eligible for service credits.

## How credits are claimed

1. The customer (or their Quillon account manager on their behalf) must request the credit **within
   30 days** of the incident.
2. Customer Success validates the breach against the helpdesk and status-monitor records.
3. Approved credits are applied to the **next invoice**; they are never paid out in cash.

## Exclusions

Credits do not apply to incidents caused by the customer's own infrastructure, misuse of the API
beyond documented rate limits, or force majeure events.
