# Retail Store Agent

A command-line retail store agent for managing sales, returns, promotions, purchasing, inventory, and store analytics.

The agent uses a local Ollama model to convert natural-language requests into structured JSON tool calls. Python then validates those tool calls and executes the actual business logic against a SQLite database.

## Quick Start

Create an environment and install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Install and start the local Ollama model:

```bash
ollama pull llama3.1:8b
ollama serve
```

In a separate terminal, start the agent:

```bash
python -m retail_agent.cli --data ./data --db ./store.db --reset
```

Optional model override:

```bash
OLLAMA_MODEL=llama3.1:8b python -m retail_agent.cli --data ./data --db ./store.db --reset
```

## Example Prompts

```text
Ring up two Classic Tees, Blue Medium, and one Canvas Tote for a walk-in paying cash, dated today.

Sarah Chen is returning one Navy Large hoodie from order O-1006. It's in good condition.

Put all hoodies on 20% off from 2026-06-20 to 2026-06-22, then ring up one Gray Medium hoodie dated 2026-06-21 and tell me the price.

What were my top five products by profit margin last month?

What's about to stock out?
```

## Architecture

```text
User message
-> Ollama planner emits JSON tool call(s)
-> Python validates the plan
-> deterministic tool layer executes the operation
-> SQLite state is updated or queried
-> CLI prints the response
```

Ollama is used only for natural-language planning. It does not calculate prices, refunds, margins, supplier choice, inventory changes, or stock-out results. Those rules are implemented in deterministic Python services.

## Domain Model

The raw CSV files are loaded into a normalized SQLite schema:

* `products`
* `skus`
* `customers`
* `suppliers`
* `supplier_offers`
* `inventory`
* `orders`
* `order_lines`
* `returns`
* `promotions`
* `purchase_orders`
* `purchase_order_lines`
* `purchase_receipts`
* `session_context`

Products and SKUs are separated because one product can have multiple sellable variants. For example, Classic Tee is one product with multiple color/size SKUs, while Canvas Tote is one product with a single SKU.

## Tool Layer

| Tool                          | Purpose                                                       |
| ----------------------------- | ------------------------------------------------------------- |
| `search_catalog`              | Search products and SKUs.                                     |
| `ring_up_sale`                | Create a sale, price items, and decrement inventory.          |
| `process_return`              | Refund a prior order and optionally restock inventory.        |
| `create_promotion`            | Create a product or category promotion.                       |
| `reorder_below_reorder_point` | Create purchase orders for low-stock SKUs.                    |
| `receive_purchase_order`      | Receive inventory against an open or inferred purchase order. |
| `top_products_by_margin`      | Report products ranked by profit margin.                      |
| `stockout_report`             | Report products near stock-out.                               |
| `get_order`                   | Fetch an order and its lines.                                 |
| `get_inventory`               | Fetch current inventory.                                      |

## Business Rules

The implementation follows the rules in `DATA_DICTIONARY.md`, including:

* Today is fixed as `2026-06-19`.
* “Last month” means May 2026.
* Costs use Northwind Supply unit costs.
* Order-level discounts are applied per unit after item-level promotions.
* Refunds use the actual historical paid price.
* Good returns restock inventory; damaged returns do not.
* Restocking chooses the lowest-cost supplier with `lead_time_days <= 10`.
* Promotion windows are inclusive.
* Promotions do not stack; the lowest resulting price wins.
* Margin is revenue from units that stayed sold minus cost of those units.
* Stock-out risk is based on reorder points and days of cover.

## Session Memory

The agent remembers context within a CLI session using the `session_context` table.

It stores fields such as:

* `last_order_id`
* `last_return_id`
* `last_po_id`
* `pending_tool_call`
* `pending_clarification`
* `last_item_context`

This allows follow-up requests like:

```text
User: Ring up a hoodie in medium for Sarah Chen.
Agent: asks for color and payment method.

User: Gray and card.
Agent: completes the pending sale.
```

It also supports references like:

```text
User: now refund that.
```

The agent can use the last order context, while still asking for any missing information such as item or return condition.

## Testing

Run the test suite:

```bash
python -m pytest -q
```

Tests cover the resolver, pricing, sales, returns, promotions, purchasing, receiving, analytics, Ollama planner validation, and multi-turn session behavior. Tests mock the Ollama planner and do not require a live Ollama server.

## Notes

This project keeps the LLM separate from the business logic. Ollama decides which tool to call and what arguments to pass. Python validates the result and executes the store operation deterministically.
