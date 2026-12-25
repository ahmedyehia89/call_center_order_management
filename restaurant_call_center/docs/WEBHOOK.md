# Caller-ID Webhook (contract of version 20.0.1.2.0)

Pops the incoming caller on the open Agent Consoles and logs the call.

## 1. Request

* Method and path: `POST /call_center/webhook/incoming_call`
* Authentication: header `X-Webhook-Token: <token>` (the query/form parameter `token` is also accepted).
  The token is the system parameter `call_center.webhook_token`, generated at install; see
  *Call Center > Configuration > Webhook & Parameters*. If the parameter is empty, every request is refused with 403.
* Body: a JSON object. The header `Content-Type: application/json` is required: without it the body cannot be read and the answer is `400 phone is required`.

## 2. Body fields

| Field | Required | Meaning |
|---|---|---|
| `phone` (or `caller`) | yes | Caller number. The customer is found by the last 9 digits against the phone and the alternative phone. |
| `call_id` | no | Your PBX call id. Stored as the external reference and used to detect retries (section 4). |
| `caller_name` | no | Shown in the popup when the number belongs to no customer. |
| `agent_login` | no | The **Odoo user login** that should receive the popup. It names a login, not a console employee: when several employees share one login it cannot target one person. An unknown login is not an error: the popup goes to every agent and the response carries a `warning`. |

## 3. Responses

* **200** `{"status": "ok", "call_id": <id>, "customer": "<customer name, else the caller_name you sent, else empty>", "known_customer": true|false}`
  * plus `"duplicate": true` when the call id is a retry (section 4); `customer` is then the customer stored on the existing call (empty when the number is unknown);
  * plus `"warning": "unknown agent_login: the call was broadcast to all agents"` when `agent_login` matches no user.
* **400** `{"status": "error", "error": "phone is required"}` or `{"status": "error", "error": "invalid JSON"}`
* **403** `{"status": "error", "error": "invalid token"}` for a wrong, missing or unset token.
* **429** `{"status": "error", "error": "rate limit exceeded"}` when either rate limit of section 5 is exceeded.

## 4. Duplicates

If `call_id` is sent and a webhook call with the same external id was created less than
`call_center.webhook_dedupe_seconds` ago (default 120), the existing call is returned with `"duplicate": true`:
no second call is created, no popup is sent and no quota is consumed. The duplicate check runs before both rate limits.
A request without `call_id` is never treated as a duplicate.

## 5. Rate limits

* **Per key**, `call_center.webhook_rate_limit_per_minute` (default 60): webhook calls created in the last minute
  with the same key. The key is the `agent_login` of the request when present, otherwise the remote address,
  truncated to 64 characters. A request without `agent_login` is therefore counted under its own address.
* **Global**, `call_center.webhook_rate_limit_global_per_minute` (default 600): all webhook calls created in the
  last minute, whatever the key.
* Either limit answers 429. Each rejection adds 1 to `call_center.webhook_rejected_total`, stores the time in
  `call_center.webhook_rejected_last` and logs a warning with the key and the limit (never the token). Both values are
  listed, with the token, in *Call Center > Configuration > Webhook & Parameters*. They are counters maintained
  by the module: do not edit them.

## 6. Parameters (`ir.config_parameter`)

| Key | Default | Meaning |
|---|---|---|
| `call_center.webhook_token` | generated | Shared secret |
| `call_center.webhook_dedupe_seconds` | 120 | Duplicate window |
| `call_center.webhook_rate_limit_per_minute` | 60 | Per-key limit |
| `call_center.webhook_rate_limit_global_per_minute` | 600 | Global limit |
| `call_center.webhook_rejected_total` | 0 | Number of 429 answers (maintained by the module) |
| `call_center.webhook_rejected_last` | empty | Time of the last 429 (maintained by the module) |
| `call_center.missed_call_minutes` | 5 | A call still *Ringing* after this is marked *Missed* |

## 7. What the contract does not guarantee

* The token is static and never expires: rotate it by editing the parameter.
* The popup exists only in the memory of a console that is open and connected when the event arrives; it is not
  replayed to a console opened later, and nothing waits for an answer.
* The call record is created (state *Ringing*) before any agent answers, so unanswered calls appear as *Missed*.

## 8. Examples

```bash
curl -s -X POST https://YOUR-ODOO/call_center/webhook/incoming_call \
  -H "Content-Type: application/json" -H "X-Webhook-Token: YOUR_TOKEN" \
  -d '{"phone": "+201012345678", "call_id": "pbx-12345", "caller_name": "Optional name"}'
# {"status": "ok", "call_id": 42, "customer": "Optional name", "known_customer": false}

# the same call_id again within 120 seconds
# {"status": "ok", "call_id": 42, "customer": "", "known_customer": false, "duplicate": true}

# a rejected request (wrong token)
curl -s -X POST https://YOUR-ODOO/call_center/webhook/incoming_call -H "Content-Type: application/json" -H "X-Webhook-Token: wrong" -d '{"phone": "1"}'
# {"status": "error", "error": "invalid token"}

# over the rate limit
# {"status": "error", "error": "rate limit exceeded"}   (HTTP 429)
```
