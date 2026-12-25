"""Local Flip Lab command line."""

import argparse
import hashlib
import json
from pathlib import Path
import time

from . import fill_model, ledger
from .market import archive_paths, normalize, read_json
from .replay import archive_request, execute, golden_request

DATA_HOME = Path("artifacts/flip-lab")
LEDGER = DATA_HOME / "ledger.sqlite"


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="Run all four execution scenarios")
    replay.add_argument("--archive", type=Path, help="Directory of real snapshots. Omit to use synthetic fixture")
    replay.add_argument("--product")
    replay.add_argument("--decision-at-ms", type=int)
    replay.add_argument("--quantity", type=int)
    replay.add_argument("--entry-delay-ms", type=int)
    replay.add_argument("--horizon-ms", type=int)
    replay.add_argument("--sell-tax-bps", type=int)
    replay.add_argument("--assumed-trade-share-bps", type=int)

    serve = commands.add_parser("serve", help="Run the local web app")
    serve.add_argument("--port", type=int, default=8018)

    verify = commands.add_parser("verify-ledger", help="Check local ledger integrity")
    verify.add_argument("--ledger", type=Path, default=LEDGER)

    forecast = commands.add_parser("forecast", help="Commit a future trial or shadow prediction")
    forecast.add_argument("trial_id")
    forecast.add_argument("product")
    forecast.add_argument("side", choices=("buy", "sell"))
    forecast.add_argument("quantity", type=int)
    forecast.add_argument("--eligible-at-ms", type=int)
    forecast.add_argument("--snapshot", type=Path)
    forecast.add_argument("--limit-millis", type=int)
    forecast.add_argument("--model", type=Path, help="Model JSON produced by fit-fills")
    forecast.add_argument("--probability", type=float, default=0.5)
    forecast.add_argument("--manual-trial", action="store_true")
    forecast.add_argument("--ledger", type=Path, default=LEDGER)

    observation = commands.add_parser("observe", help="Record a manually observed order state")
    observation.add_argument("trial_id")
    observation.add_argument("state", choices=sorted(ledger.TRIAL_STATES))
    observation.add_argument("filled", type=int)
    observation.add_argument("--observed-at-ms", type=int)
    observation.add_argument("--limit-millis", type=int, help="Actual limit price when state is placed")
    observation.add_argument("--quantity", type=int, help="Actual order size when state is placed")
    observation.add_argument("--ledger", type=Path, default=LEDGER)

    fit = commands.add_parser("fit-fills", help="Fit only on observable manual trials before the cutoff")
    fit.add_argument("--cutoff-ms", required=True, type=int)
    fit.add_argument("--output", type=Path)
    fit.add_argument("--ledger", type=Path, default=LEDGER)

    score = commands.add_parser("score-fills", help="Score later forecasts against a training-only baseline")
    score.add_argument("--frozen-at-ms", type=int, required=True)
    score.add_argument("--model-id", required=True)
    score.add_argument("--baseline-probability", type=float, required=True)
    score.add_argument("--ledger", type=Path, default=LEDGER)

    return cli


def replay_command(args: argparse.Namespace) -> dict:
    keys = ("quantity", "entry_delay_ms", "horizon_ms", "sell_tax_bps", "assumed_trade_share_bps")
    changes = {key: getattr(args, key) for key in keys if getattr(args, key) is not None}
    if args.archive:
        if not args.product:
            raise ValueError("--product is required with --archive")
        request, coverage = archive_request(
            archive_paths(args.archive), args.product, args.decision_at_ms, **changes
        )
        provenance = "observed_quotes"
    else:
        if args.product or args.decision_at_ms is not None:
            raise ValueError("--product and --decision-at-ms require --archive")
        request = golden_request()
        request["policy"].update(changes)
        coverage = {"fixtures": 1}
        provenance = "synthetic_fixture"
    return {"provenance": provenance, "coverage": coverage, **execute(request)}


def forecast_command(args: argparse.Namespace) -> dict:
    current_ms = time.time_ns() // 1_000_000
    data = {
        "product_id": args.product,
        "side": args.side,
        "quantity": args.quantity,
        "limit_millis": args.limit_millis,
        "eligible_at_ms": args.eligible_at_ms or current_ms + 5 * 60_000,
        "model_id": "constant-probability" if args.probability == 0.5 else f"constant-{args.probability!r}",
        "probability": args.probability,
        "provenance": "manual_trial" if args.manual_trial else "shadow",
    }
    if args.snapshot:
        book = normalize(read_json(args.snapshot), args.product)
        if book is None or not 0 <= current_ms - book["source_at_ms"] <= 180_000:
            raise ValueError("forecast needs a usable Bazaar quote no more than three minutes old")
        if book["available_at_ms"] > current_ms:
            raise ValueError("snapshot was not available at decision time")
        data["snapshot_source_at_ms"] = book["source_at_ms"]
        data["snapshot_available_at_ms"] = book["available_at_ms"]
        data["normalized_book_sha256"] = hashlib.sha256(
            ledger.canonical(book).encode("utf-8")
        ).hexdigest()
        if data["limit_millis"] is None:
            side = "bids" if args.side == "buy" else "asks"
            data["limit_millis"] = book[side][0]["price_millis"]
        data["features"] = fill_model.feature_vector(
            book, args.side, args.quantity, data["limit_millis"]
        )
    if args.model:
        if "features" not in data:
            raise ValueError("--model requires a current --snapshot")
        model = json.loads(args.model.read_text())
        if model["training_cutoff_ms"] > current_ms:
            raise ValueError("model training cutoff is in the future")
        data["model_id"] = model["model_id"]
        data["probability"] = fill_model.probability(model, data["features"])
    return ledger.append(args.ledger, "forecast", args.trial_id, data)


def main() -> None:
    cli = parser()
    args = cli.parse_args()
    try:
        if args.command == "serve":
            import uvicorn

            uvicorn.run("flip_lab.web:app", host="127.0.0.1", port=args.port)
            return
        if args.command == "replay":
            result = replay_command(args)
        elif args.command == "verify-ledger":
            result = ledger.verify(args.ledger)
        elif args.command == "forecast":
            result = forecast_command(args)
        elif args.command == "observe":
            result = ledger.append(args.ledger, "observation", args.trial_id, {
                "state": args.state, "filled": args.filled,
                "limit_millis": args.limit_millis, "quantity": args.quantity,
                "observed_at_ms": args.observed_at_ms or time.time_ns() // 1_000_000,
            })
        elif args.command == "fit-fills":
            result = fill_model.fit(args.ledger, args.cutoff_ms)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("x", encoding="utf-8") as handle:
                    json.dump(result, handle, indent=2)
                    handle.write("\n")
        else:
            result = ledger.score_fills(
                args.ledger, frozen_at_ms=args.frozen_at_ms,
                model_id=args.model_id, baseline_probability=args.baseline_probability,
            )
    except (ValueError, OSError, RuntimeError) as exc:
        cli.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
