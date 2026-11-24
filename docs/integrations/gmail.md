# Gmail

* **API:** Gmail API v1, reads only: `GET /gmail/v1/users/me/profile`,
  `GET /gmail/v1/users/me/messages/{id}?format=full`, `GET /gmail/v1/users/me/drafts/{id}`.
* **Credential:** OAuth access token with `https://www.googleapis.com/auth/gmail.readonly`. This
  scope exposes the whole mailbox; you may decline it. Supply a token via an env handle; token
  refresh is outside Core.
* **Correlation:** the sent message carries the header `X-BaseCognition-Task: <task key>`.
* **Minimization:** message bodies are never stored. Evidence keeps a digest and length of the
  normalized `text/plain` body, recipients, subject, labels and attachment metadata.

```yaml
connections:
  - {connection_id: mail_read, provider_id: gmail, base_url: https://gmail.googleapis.com,
     secret: env:GMAIL_ACCESS_TOKEN, account_identity: support@acme.example,
     allowed_hosts: [gmail.googleapis.com], allowed_operations: [get_message, get_draft]}
```

**Limitations:** a SENT label is not delivery or read confirmation. Label presence is not
semantic correctness.
