# Stripe

* **API:** REST `https://api.stripe.com`, reads only: `GET /v1/account`, `GET /v1/refunds`
  (`payment_intent` or `charge` filter, `starting_after` pagination),
  `GET /v1/payment_intents/{id}`, `GET /v1/subscriptions/{id}`.
* **Credential:** a restricted key with read access to Refunds, PaymentIntents, Subscriptions and
  Account. Test-mode keys are recommended for evaluation.
* **Correlation:** set `metadata.request_id` on refunds, PaymentIntents and subscriptions when
  your workflow creates them. Without it, results are inconclusive by design.
* **Contracts:** refund_completed, payment_succeeded, subscription_created,
  subscription_cancelled, subscription_cancellation_scheduled.

```yaml
connections:
  - connection_id: payments_read
    provider_id: stripe
    base_url: https://api.stripe.com
    secret: env:STRIPE_RESTRICTED_KEY
    account_identity: acct_XXXXXXXX        # evidence from any other account is rejected
    allowed_hosts: [api.stripe.com]
    allowed_operations: [find_refund_by_request, list_refunds_for_request, get_payment_intent, get_subscription]
```

**Limitations:** processor status is not bank posting or settlement. Refunds without a request key
are "correlation unestablished". Refunds linked to another request are ignored. Duplicate detection
is scoped to the request key and complete pagination.
