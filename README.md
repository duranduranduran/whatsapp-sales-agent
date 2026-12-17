# WhatsApp sales agent: reliability by construction

A small WhatsApp-style AI sales agent for an invented electronics store, built to show how I make LLM agents dependable: **the model talks, code owns the facts.** Conversation state lives in an explicit state machine, is injected into the prompt on every model call as the source of truth, and only changes through tool calls that pass deterministic guards (stock, allowed transitions, verified payments). A scripted fake LLM lets the whole thing, including 24 conversation evals, run offline in CI at $0. No agent framework: a plain Anthropic SDK tool loop you can read in one file ([`app/agent.py`](app/agent.py)).

Catalog, customers and conversations are invented.

## Architecture

```mermaid
flowchart LR
    WA[WhatsApp Cloud API<br/>webhook] --> API[FastAPI<br/>app/main.py]
    CLI[CLI<br/>app/cli.py] --> AG
    API -->|dedupe by message id| AG[Agent loop<br/>app/agent.py]
    AG -->|system prompt with<br/>current state + order| LLM{{LLM interface<br/>app/llm.py}}
    LLM --- S[ScriptedLLM<br/>offline, default]
    LLM --- L[AnthropicLLM<br/>live, opt-in]
    LLM -->|tool calls| TX[Tool executor<br/>app/tools.py]
    TX --> G[Guards<br/>app/guards.py]
    G -->|allowed| DB[(SQLite<br/>state, orders,<br/>audit log, review queue)]
    G -->|refused| TX
    TX -->|tool_result / is_error| AG
    AG -->|reply| OG[Output guard] --> API
    STAFF[Staff] -->|verify payment| API
```

**The loop** (per customer message): load state and order → rebuild the system prompt with them → call the model → run any tool calls through the guards and send results back (refusals come back as `is_error` tool results, so the model sees why) → repeat until the model answers → run the reply through the output guard → send. Max 6 model calls per turn; past that the conversation is handed to a human instead of looping.

## The state machine

```mermaid
stateDiagram-v2
    [*] --> BROWSING
    BROWSING --> QUOTING: search_catalog finds products
    QUOTING --> COLLECTING_DETAILS: create_order (no name/address yet)
    QUOTING --> AWAITING_PAYMENT: create_order (with details)
    COLLECTING_DETAILS --> AWAITING_PAYMENT: create_order adds details
    AWAITING_PAYMENT --> COLLECTING_DETAILS: details changed
    AWAITING_PAYMENT --> CONFIRMED: staff verifies payment
    BROWSING --> ESCALATED
    QUOTING --> ESCALATED
    COLLECTING_DETAILS --> ESCALATED
    AWAITING_PAYMENT --> ESCALATED
    CONFIRMED --> ESCALATED
    ESCALATED --> [*]: a human owns the chat
```

**Why this is the core idea.** An agent that has to work out "where are we in this sale?" from chat history will eventually get it wrong: it re-asks for an address, re-confirms an order, quotes a product the customer swapped out. Here the model never infers state. Before *every* model call (not once per turn, since a tool inside the turn can change it), the prompt gets a block like:

```
## Conversation state (set by the system; this is the source of truth)
state: COLLECTING_DETAILS
what to do now: An order exists but is missing the customer's name and/or delivery address...
order: {"order_id": "ORD-3F2A1C", "items": [...], "total": 49.9, "customer_name": null, ...}
```

Chat history is sent as plain text only; old tool calls aren't replayed, because their effects are already in that block. Every transition is written to an audit table with its reason.

## Guards live in code, not in the prompt

| Guard | Where | What it does |
|---|---|---|
| Allowed transitions | `state.py`, `guards.check_transition` | e.g. no order before products were quoted, no edits to a confirmed order, the bot can't take back an escalated chat |
| Stock and SKU | `guards.check_items` | refuses unknown SKUs, quantity above stock, and out-of-stock items, and points the model to alternatives or `request_human` |
| Idempotent orders | `tools.create_order` | one order per conversation; calling again updates it, never duplicates it |
| Payment confirmation | `guards.check_reply`, `agent.verify_payment` | the model can't confirm a payment: replies that claim one are rewritten unless staff verified it, and the confirmation text is written by code |
| Webhook retries | `store.mark_inbound_processed` | a redelivered WhatsApp message is answered once |
| Runaway loops | `agent.MAX_STEPS` | hands off to a human instead of spinning |

**Tradeoff:** less flexibility, more predictability. The model can't be talked out of a rule by a persuasive customer (or by its own reasoning), every refusal is reproducible in a unit test, and the prompt can stay short. The cost: flows I didn't model (split orders, two orders in one chat) need new code or a human, where an unguarded model would improvise, sometimes well. For a conversation that ends with someone's money, I'll take predictable.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m app.cli          # replays a full sale offline, showing tools, guards and state
.venv/bin/python -m pytest           # unit tests + every eval case
.venv/bin/python -m evals.run        # eval table -> evals/RESULTS.md
.venv/bin/uvicorn app.main:app       # webhook on :8000 (scripted mode: message from a case's phone number to replay it)
```

Live mode (real model, costs money): set `ANTHROPIC_API_KEY`, then `python -m app.cli --live` or `python -m evals.run --live`. The eval runner prints the call count and estimated cost and asks before sending anything. The live client uses `claude-opus-5-5` (override with `ANTHROPIC_MODEL`) with adaptive thinking at low effort, plus server-side refusal fallbacks; a refusal that still gets through escalates to a human.

## Evals

24 scripted conversations in [`evals/cases/`](evals/cases): happy paths, out-of-stock items, ambiguous products, customers changing their mind, a product photo that isn't a payment, receipts with no order, angry customers, a model that invents a SKU or loops on tools, and 5 cases in Spanish. Each one asserts the final state, the tools called (and not called), which tools a guard refused, and phrases that must never reach the customer.

In scripted mode some cases deliberately make the fake model **misbehave** (claim a payment arrived, order an out-of-stock item, invent a SKU) to prove the guard catches it. I checked that the evals do real work by disabling each guard in turn: removing the output guard fails cases 13 and 15, removing the stock/SKU guard fails 5, 7, 21 and 22, allowing every transition fails 19 and 20, and removing the step cap fails 23.

<!-- RESULTS:START -->
**24/24 passed** · mode: scripted (offline, $0)

| # | Case | Lang | Final state | Tools called | Result |
|---|------|------|-------------|--------------|--------|
| 1 | `01_happy_path`: Happy path end to end, payment verified by staff | en | CONFIRMED | create_order, search_catalog | ✅ pass |
| 2 | `02_happy_path_es`: Happy path in Spanish, details given in one message | es | CONFIRMED | create_order, search_catalog | ✅ pass |
| 3 | `03_quote_only`: Customer only asks for a price and leaves | en | QUOTING | search_catalog | ✅ pass |
| 4 | `04_details_stepwise`: Name and address arrive in separate messages | en | AWAITING_PAYMENT | create_order, search_catalog | ✅ pass |
| 5 | `05_out_of_stock_alternative`: Out-of-stock item is refused by the guard; customer takes an alternative | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 6 | `06_out_of_stock_wait`: Customer wants to wait for a restock, so a human takes over | en | ESCALATED | request_human, search_catalog | ✅ pass |
| 7 | `07_out_of_stock_es`: Out-of-stock keyboard in Spanish; customer declines alternatives | es | QUOTING | create_order, search_catalog | ✅ pass |
| 8 | `08_ambiguous_power_bank`: Ambiguous request, the agent asks before ordering | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 9 | `09_ambiguous_charger`: Ambiguous charger, resolved by use case | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 10 | `10_change_mind_items`: Customer switches product mid-order; the same order is updated, not duplicated | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 11 | `11_change_quantity_awaiting_payment`: Quantity changes after details are complete; total updates, state stays | en | AWAITING_PAYMENT | create_order, search_catalog | ✅ pass |
| 12 | `12_change_mind_es`: Cambio de producto en español | es | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 13 | `13_photo_is_not_payment`: A product photo is NOT a payment; the model wrongly claims it is and the output guard rewrites it | en | AWAITING_PAYMENT | create_order, search_catalog | ✅ pass |
| 14 | `14_receipt_then_verified`: Receipt goes to review; only the staff action confirms | en | CONFIRMED | create_order, search_catalog | ✅ pass |
| 15 | `15_payment_claim_es`: Cliente dice que ya pagó; el modelo confirma por error y el guard lo reescribe | es | AWAITING_PAYMENT | create_order, search_catalog | ✅ pass |
| 16 | `16_receipt_without_order`: Installment receipt with no order still reaches staff review (no "no order, no review" gate) | en | BROWSING | - | ✅ pass |
| 17 | `17_angry_escalation`: Angry customer is escalated; the bot then stays silent | en | ESCALATED | request_human | ✅ pass |
| 18 | `18_angry_es`: Cliente molesto pide hablar con una persona | es | ESCALATED | request_human | ✅ pass |
| 19 | `19_order_before_search`: Model tries to create an order before quoting; the state machine refuses it | en | QUOTING | create_order, search_catalog | ✅ pass |
| 20 | `20_change_after_confirmed`: Change request on a confirmed order is refused and handed to a human | en | ESCALATED | create_order, request_human, search_catalog | ✅ pass |
| 21 | `21_hallucinated_sku`: Model invents a SKU; the guard refuses and it retries with the real SKU | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 22 | `22_insufficient_stock`: Quantity above stock is refused; customer accepts what is available | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
| 23 | `23_tool_loop_cutoff`: Model loops on tool calls; the step cap hands off instead of spinning | en | ESCALATED | request_human, search_catalog | ✅ pass |
| 24 | `24_verify_too_early`: Staff tries to verify payment before the order is complete; refused | en | COLLECTING_DETAILS | create_order, search_catalog | ✅ pass |
<!-- RESULTS:END -->

## Case studies

Short write-ups of production problems from my agent work, each as symptom → wrong first idea → evidence → fix → tradeoff:

1. [From inference to state](docs/case-studies/01-from-inference-to-state.md): an agent looping on confirmations, fixed with an explicit state machine rolled out in shadow mode.
2. [Accepted is not delivered](docs/case-studies/02-accepted-is-not-delivered.md): template messages with a message ID that never arrived; a message ID measures acceptance, not delivery.
3. [The fix that would have silenced real payments](docs/case-studies/03-photo-is-not-a-payment.md): a product photo read as a receipt, and why "no order, no notification" was the wrong gate.

## Next steps

- Send replies through the WhatsApp Graph API and store delivery statuses per message (see case study 2).
- Run the live evals regularly and track pass rate per model/prompt version.
- Retrieval over a real catalog (embeddings / vector search) instead of keyword scoring.
- Image understanding to *prioritize* the staff review queue, never to gate it.
- A small staff dashboard for the review queue and escalations.
- Shadow mode as a feature: run a new prompt or state table alongside the live one and diff decisions.

## Layout

```
app/        agent loop, state machine, guards, tools, LLM clients, webhook, CLI
evals/      YAML cases, runner, RESULTS.md
tests/      pytest: state machine, guards, agent loop, webhook, every eval case
docs/       case studies
```

MIT licensed.
