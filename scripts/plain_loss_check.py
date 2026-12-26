"""Count July plain outcomes, preserving failed attempts as a separate category."""
from collections import Counter
import json

from backtest.engine import Tick
from backtest.runner import run_backtest
from scripts.rescore_july import AUDIT, REPORT, TAX, write_csv


def main():
    records = []
    for arm in ["original", "matched"]:
        total = Counter()
        for path in sorted((AUDIT / "reproduced/items").glob("*.json")):
            d = json.loads(path.read_text())
            eligible = {p["timestamp"] for p in d["predictions"]}
            ticks = [Tick(p["timestamp"], p["buy_price"], p["sell_price"]) for p in d["prices"]]
            signals = ["flat" if arm == "original" or t.timestamp in eligible else "down"
                       for t in ticks]
            trades = run_backtest(ticks, signals, 5, TAX)
            if arm == "original":
                assert [t.net_profit for t in trades] == [
                    t["net_profit"] for t in d["strategies"]["pure_market_making"]["trades"]]
            c = Counter(attempts=len(trades), closed=0, wins=0, losses=0, flat=0,
                        missed_buy=0, missed_sale=0, loss_coins=0.0, net_coins=0.0)
            for t in trades:
                c["net_coins"] += t.net_profit
                if not t.filled:
                    c["missed_buy" if t.buy_fill_tick < 0 else "missed_sale"] += 1
                    continue
                c["closed"] += 1
                c["losses" if t.net_profit < 0 else "wins" if t.net_profit > 0 else "flat"] += 1
                c["loss_coins"] += min(t.net_profit, 0.0)
            total.update(c)
            records.append(dict(arm=arm, product=path.stem, **c))
        print(arm, total, [r["product"] for r in records if r["arm"]==arm and r["losses"]])
        print(total["losses"]/total["closed"], total["losses"]/total["attempts"])
    assert len(records)==40
    write_csv(REPORT / "plain_losses.csv", records)


if __name__ == "__main__":
    main()
