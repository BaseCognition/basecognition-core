# Shopify

* **API:** Admin GraphQL, API version pinned to `2024-10`, via provider-defined, reviewed queries
  only (`POST /admin/api/2024-10/graphql.json`; mutations are refused client-side). Re-verify
  field names when changing the pinned version.
* **Credential:** a custom-app access token (`X-Shopify-Access-Token`) with `read_orders` (and
  fulfillment read access).
* **Correlation:** the order has custom attribute `bc_task_key` equal to the task key, or the tag
  `bc:<task key>`. Replacement orders also need the custom attribute `original_order_id`.
* **Money:** decimal amounts are converted to integer minor units (zero-decimal currencies
  handled). Sub-minor precision is a schema mismatch.

```yaml
connections:
  - {connection_id: shop_read, provider_id: shopify, base_url: https://acme.myshopify.com,
     secret: env:SHOPIFY_ADMIN_TOKEN, account_identity: acme, allowed_hosts: [acme.myshopify.com],
     allowed_operations: [get_order, find_orders_by_task_key, list_fulfillments]}
```

**Limitations:** order creation is not payment capture. Fulfillment is not delivery.
`find_orders_by_task_key` relies on Shopify's search index, which may lag.
