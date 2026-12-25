# Flip Lab starting audit

December 25, 2026

## Reproduced result

The existing seven-feature evaluation was rerun from the saved v1 evaluation inputs. Its JSON result matched the checked-in baseline exactly.

- 20 eligible products and 5,601 held-out predictions.
- Against plain market making, the ML-gated strategy won on 6 products, tied on 3 and lost on 11.
- Macro-F1 was 0.4368. No item had a positive reported 95% interval for the ML-minus-plain mean return.
- The 19-of-20 claim in the newer project notes is not the result reproduced by this protocol. A separate run that produced that claim has not been established.

See [the original baseline protocol and report](baseline_7feature.md). The historical input used here is a two-hour aggregate. It cannot validate minute-scale execution or individual orders.

## Material execution assumptions

1. A crossing quote triggers a full one-unit fill. The v1 engine does not model the quantity available at each price, queue position or partial completion.
2. After a buy fills, the exit gets its own look-ahead window. This differs from the fixed one-window policy in v2.
3. A buy followed by an exit timeout contributes zero P&L in v1. A v2 position retains the units purchased and the associated cash debit. A later visible-depth close may liquidate all, some or none of those units.
4. The original Rust pipeline publishes aggregate quick-status fields. V2 archives the actual visible book levels separately. A recorded level still does not establish what trades occurred between polls.

These are differences in simulation assumptions. They do not establish a measured profit gap on live data. The first v2 numerical comparison is the documented synthetic fixture. The real-order pilot tests whether its underlying queue assumptions can be calibrated.
