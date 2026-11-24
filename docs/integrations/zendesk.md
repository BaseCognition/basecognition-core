# Zendesk

* **API:** Support API v2, reads only: `GET /api/v2/tickets/{id}.json`,
  `GET /api/v2/tickets/{id}/audits.json` (cursor pagination).
* **Credential:** an API token for a dedicated, restricted agent (Zendesk tokens are not
  read-scoped; restrict the agent's permissions instead).
* **Correlation:** ticket `external_id` equals the task key, or the ticket carries the tag
  `bc-<task key>`.

```yaml
connections:
  - {connection_id: support_read, provider_id: zendesk, base_url: https://acme.zendesk.com,
     secret: env:ZENDESK_TOKEN, account_identity: acme, allowed_hosts: [acme.zendesk.com],
     allowed_operations: [get_ticket, list_ticket_audits]}
```

The auth header is `Authorization: Bearer <token>` by default. If you use email/token basic
auth, place a pre-encoded credential behind a compatible proxy or extend the adapter.
**Limitation:** solved/closed is not proof the customer's issue is resolved.
