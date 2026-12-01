# Limit order books

A limit order states a side, quantity, and worst acceptable price. A buy limit
can pay no more than its limit; a sell limit can receive no less. Unmatched
limit quantity can wait in a price-level queue. A market order requests
immediate execution against available opposing interest, so its final price is
not known in advance and it may fill only partially.

The **bid book** contains resting buy interest and the **ask book** contains
resting sell interest. The best bid is the highest displayed buy price; the
best ask is the lowest displayed sell price. The gap is the quoted spread. If
the two best quotes exist, their average is the midprice, a simple reference
price rather than a guaranteed executable price.

When a new order crosses the opposite quote, a continuous limit-order book
matches it. Better prices have priority; orders at the same price are usually
ordered by time under a price-time rule. This project uses that rule in its
simulated book. Real venues can have different rules and additional order
types.
