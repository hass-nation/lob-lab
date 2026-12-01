# Matching engine behavior

## Order acceptance

An order has a unique identifier, participant identifier, side, positive
quantity, type, and (for limit orders) positive limit price. Prices and
quantities are held as `Decimal`. Event times must be timezone-aware and may
not move backwards within an engine. A configured tick size must divide a
limit price exactly.

Market orders have no price and are immediate-or-cancel. A GTC limit order
rests when it cannot execute fully. IOC limit orders execute against available
crossing liquidity, then leave the book with any residual quantity reported as
unfilled. Expiry uses an exclusive deadline.

## Priority and execution

The best bid is the highest bid; the best ask is the lowest ask. Better price
has priority, then earlier acceptance sequence at that price. Incoming buys
match asks priced at or below their limit; incoming sells match bids priced at
or above their limit. A market order crosses every available contra level.
Each fill uses the resting order's price and the minimum of the two remaining
quantities.

The engine processes an event atomically in one Python call. It is not a
multi-threaded or exchange-certified matching core. Same-owner orders can
currently trade with each other.

## Queue position

`queue_position(order_id)` returns the sum of remaining quantity ahead at the
same price. It returns `None` for an order that is not resting. This is a
displayed-book estimate and says nothing about hidden liquidity or venue queue
allocation rules.

## Accounting

For each fill, buyer cash decreases by notional and seller cash increases by
notional. Both parties pay their configured fee. Inventory changes by positive
quantity for buys and negative quantity for sells. Accounts can hold negative
inventory. Realized PnL is updated when inventory is reduced or crossed through
zero; open inventory is not marked to market here.

## Book statistics

- **Spread:** best ask minus best bid, when both sides exist.
- **Midprice:** arithmetic mean of best ask and best bid.
- **Microprice:** `(ask * bid_qty + bid * ask_qty) / (bid_qty + ask_qty)` using
  quantities at the best levels.
- **Depth:** remaining quantity and order count aggregated at each price.

Statistics are unavailable where the required quote side is absent. Empty
best-level quantities do not arise because fully filled orders are removed.
