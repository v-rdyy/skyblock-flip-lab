use anyhow::{bail, ensure, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
pub struct Level {
    pub price_millis: u64,
    pub quantity: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Book {
    pub source_at_ms: u64,
    pub available_at_ms: u64,
    pub bids: Vec<Level>,
    pub asks: Vec<Level>,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Naive,
    Optimistic,
    Queue,
    QuoteCrossing,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Policy {
    pub decision_at_ms: u64,
    pub quantity: u64,
    pub entry_delay_ms: u64,
    pub horizon_ms: u64,
    pub max_quote_age_ms: u64,
    pub max_gap_ms: u64,
    pub close_grace_ms: u64,
    pub price_step_millis: u64,
    pub sell_tax_bps: u32,
    pub assumed_trade_share_bps: u32,
}

#[derive(Debug, Deserialize)]
pub struct Request {
    pub product_id: String,
    pub books: Vec<Book>,
    pub policy: Policy,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Side {
    Buy,
    Sell,
}

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
enum Mechanism {
    AssumedFullFill,
    DepthDepletion,
    QuoteCrossing,
    ForcedClose,
}

#[derive(Debug, Serialize)]
pub struct Fill {
    side: Side,
    mechanism: Mechanism,
    source_at_ms: u64,
    available_at_ms: u64,
    price_millis: u64,
    quantity: u64,
    fee_millis: i128,
}

#[derive(Debug, Serialize)]
pub struct ResultRow {
    mode: Mode,
    status: &'static str,
    placed_at_ms: Option<u64>,
    buy_limit_millis: Option<u64>,
    deadline_ms: u64,
    bought: u64,
    sold: u64,
    inventory: u64,
    net_cash_change_millis: i128,
    closed_pnl_millis: Option<i128>,
    inventory_reference_millis: Option<i128>,
    zero_inventory_stress_millis: i128,
    tax_millis: i128,
    skipped_stale_books: usize,
    gaps_without_flow: usize,
    fills: Vec<Fill>,
}

#[derive(Debug, Serialize)]
pub struct Report {
    product_id: String,
    policy: Policy,
    input_books: usize,
    scenarios: Vec<ResultRow>,
}

#[derive(Debug)]
struct Order {
    limit: u64,
    remaining: u64,
    ahead: u64,
}

impl Book {
    fn levels(&self, side: Side) -> &[Level] {
        match side {
            Side::Buy => &self.bids,
            Side::Sell => &self.asks,
        }
    }

    fn validate(&self) -> Result<()> {
        ensure!(
            self.source_at_ms > 0 && self.available_at_ms >= self.source_at_ms,
            "snapshot timestamps must be positive and available time cannot precede source time"
        );
        for side in [Side::Buy, Side::Sell] {
            let levels = self.levels(side);
            ensure!(
                !levels.is_empty() && levels.len() <= 100,
                "invalid book depth"
            );
            ensure!(
                levels.iter().all(|level| level.price_millis > 0
                    && level.quantity > 0
                    && level.price_millis <= 1_000_000_000_000_000),
                "invalid price or quantity"
            );
            ensure!(
                levels.windows(2).all(|pair| match side {
                    Side::Buy => pair[0].price_millis > pair[1].price_millis,
                    Side::Sell => pair[0].price_millis < pair[1].price_millis,
                }),
                "book levels must be unique and sorted best first"
            );
        }
        ensure!(
            self.bids[0].price_millis < self.asks[0].price_millis,
            "crossed book"
        );
        Ok(())
    }

    // Absence means zero only within the snapshot's visible price range.
    fn visible_at(&self, side: Side, price: u64) -> Option<u64> {
        let levels = self.levels(side);
        if let Some(level) = levels.iter().find(|level| level.price_millis == price) {
            return Some(level.quantity);
        }
        let worst = levels.last()?.price_millis;
        match side {
            Side::Buy if price >= worst => Some(0),
            Side::Sell if price <= worst => Some(0),
            _ => None,
        }
    }

    fn at_best(&self, side: Side, price: u64) -> bool {
        match side {
            Side::Buy => price >= self.bids[0].price_millis,
            Side::Sell => price <= self.asks[0].price_millis,
        }
    }
}

impl Policy {
    fn validate(&self) -> Result<()> {
        ensure!(
            (1..=1_000_000_000).contains(&self.quantity),
            "quantity out of range"
        );
        ensure!(self.decision_at_ms > 0, "decision time must be positive");
        ensure!(
            self.horizon_ms > 0 && self.max_quote_age_ms > 0 && self.max_gap_ms > 0,
            "horizon, quote age and maximum gap must be positive"
        );
        ensure!(
            self.price_step_millis <= 1_000_000_000_000_000,
            "price step out of range"
        );
        ensure!(
            self.sell_tax_bps <= 10_000 && self.assumed_trade_share_bps <= 10_000,
            "basis points must be between 0 and 10000"
        );
        self.decision_at_ms
            .checked_add(self.entry_delay_ms)
            .and_then(|start| start.checked_add(self.horizon_ms))
            .and_then(|end| end.checked_add(self.close_grace_ms))
            .ok_or_else(|| anyhow::anyhow!("policy timestamps overflow"))?;
        Ok(())
    }
}

impl Order {
    fn new(book: &Book, side: Side, quantity: u64, step: u64) -> Self {
        let bid = book.bids[0].price_millis;
        let ask = book.asks[0].price_millis;
        let limit = match side {
            Side::Buy => bid.saturating_add(step).min(ask - 1),
            Side::Sell => ask.saturating_sub(step).max(bid + 1),
        };
        let ahead = book.visible_at(side, limit).unwrap_or(0);
        Self {
            limit,
            remaining: quantity,
            ahead,
        }
    }
}

fn simulated_fee(gross_millis: i128, tax_bps: u32) -> i128 {
    (gross_millis * i128::from(tax_bps) + 5_000) / 10_000
}

impl ResultRow {
    fn record(
        &mut self,
        book: &Book,
        side: Side,
        mechanism: Mechanism,
        price: u64,
        quantity: u64,
        tax_bps: u32,
    ) {
        let gross = i128::from(price) * i128::from(quantity);
        let fee = match side {
            Side::Buy => {
                self.bought += quantity;
                self.inventory += quantity;
                self.net_cash_change_millis -= gross;
                0
            }
            Side::Sell => {
                self.sold += quantity;
                self.inventory -= quantity;
                let fee = simulated_fee(gross, tax_bps);
                self.net_cash_change_millis += gross - fee;
                self.tax_millis += fee;
                fee
            }
        };
        self.fills.push(Fill {
            side,
            mechanism,
            source_at_ms: book.source_at_ms,
            available_at_ms: book.available_at_ms,
            price_millis: price,
            quantity,
            fee_millis: fee,
        });
    }
}

fn try_order(
    order: &mut Order,
    side: Side,
    book: &Book,
    previous: Option<&Book>,
    opposite: &mut [Level],
    policy: &Policy,
    result: &mut ResultRow,
) {
    if result.mode == Mode::Naive {
        result.record(
            book,
            side,
            Mechanism::AssumedFullFill,
            order.limit,
            order.remaining,
            policy.sell_tax_bps,
        );
        order.remaining = 0;
        return;
    }

    // A simulated resting order can trade only at its limit in this scenario.
    // Several simulated exits share the observed bid quantity at each level.
    let mut crossed = false;
    for level in opposite {
        let crosses = match side {
            Side::Buy => level.price_millis <= order.limit,
            Side::Sell => level.price_millis >= order.limit,
        };
        if !crosses || order.remaining == 0 {
            break;
        }
        let quantity = order.remaining.min(level.quantity);
        if quantity > 0 {
            level.quantity -= quantity;
            order.remaining -= quantity;
            result.record(
                book,
                side,
                Mechanism::QuoteCrossing,
                order.limit,
                quantity,
                policy.sell_tax_bps,
            );
            order.ahead = 0;
            crossed = true;
        }
    }
    // Quote crossing already supplied the evidence for this order on this snapshot.
    if result.mode == Mode::QuoteCrossing || order.remaining == 0 || crossed {
        return;
    }

    let Some(previous) = previous else { return };
    let (Some(before), Some(after)) = (
        previous.visible_at(side, order.limit),
        book.visible_at(side, order.limit),
    ) else {
        return;
    };
    // The ordinary book cannot identify executed volume. The trade share is a
    // scenario assumption applied only to an observed decline at this price.
    let assumed = (u128::from(before.saturating_sub(after))
        * u128::from(policy.assumed_trade_share_bps)
        / 10_000) as u64;
    let available = if result.mode == Mode::Queue {
        let ahead_consumed = order.ahead.min(assumed);
        order.ahead -= ahead_consumed;
        assumed - ahead_consumed
    } else if previous.at_best(side, order.limit) || book.at_best(side, order.limit) {
        assumed
    } else {
        0
    };
    let quantity = order.remaining.min(available);
    if quantity > 0 {
        order.remaining -= quantity;
        result.record(
            book,
            side,
            Mechanism::DepthDepletion,
            order.limit,
            quantity,
            policy.sell_tax_bps,
        );
    }
}

fn replay(books: &[Book], policy: &Policy, mode: Mode) -> ResultRow {
    let start = policy.decision_at_ms + policy.entry_delay_ms;
    let deadline = start + policy.horizon_ms;
    let mut result = ResultRow {
        mode,
        status: "no_eligible_entry",
        placed_at_ms: None,
        buy_limit_millis: None,
        deadline_ms: deadline,
        bought: 0,
        sold: 0,
        inventory: 0,
        net_cash_change_millis: 0,
        closed_pnl_millis: None,
        inventory_reference_millis: None,
        zero_inventory_stress_millis: 0,
        tax_millis: 0,
        skipped_stale_books: 0,
        gaps_without_flow: 0,
        fills: Vec::new(),
    };
    let mut previous: Option<&Book> = None;
    let mut buy: Option<Order> = None;
    // Exit sizes at an identical limit share one queue position and one depth budget.
    // This is a pooled paper order, with conservative queue priority on size increases.
    let mut exits: BTreeMap<u64, Order> = BTreeMap::new();
    let mut saw_close_window = false;
    for book in books {
        if book.available_at_ms < start {
            continue;
        }
        if book.available_at_ms > deadline + policy.close_grace_ms {
            break;
        }
        if book.available_at_ms - book.source_at_ms > policy.max_quote_age_ms {
            result.skipped_stale_books += 1;
            previous = None;
            continue;
        }
        if book.available_at_ms >= deadline {
            saw_close_window = true;
            for level in &book.bids {
                let quantity = result.inventory.min(level.quantity);
                if quantity == 0 {
                    break;
                }
                result.record(
                    book,
                    Side::Sell,
                    Mechanism::ForcedClose,
                    level.price_millis,
                    quantity,
                    policy.sell_tax_bps,
                );
            }
            if result.inventory > 0 {
                let gross = i128::from(result.inventory)
                    * i128::from(book.bids.last().unwrap().price_millis);
                result.inventory_reference_millis =
                    Some(gross - simulated_fee(gross, policy.sell_tax_bps));
            }
            break;
        }

        let placing_buy = buy.is_none();
        if placing_buy {
            let order = Order::new(book, Side::Buy, policy.quantity, policy.price_step_millis);
            result.placed_at_ms = Some(book.available_at_ms);
            result.buy_limit_millis = Some(order.limit);
            buy = Some(order);
        }
        let contiguous_previous = previous.filter(|prev| {
            book.source_at_ms - prev.source_at_ms <= policy.max_gap_ms
                && book.available_at_ms - prev.available_at_ms <= policy.max_gap_ms
        });
        if previous.is_some() && contiguous_previous.is_none() {
            result.gaps_without_flow += 1;
        }

        let mut bids = book.bids.clone();
        for order in exits.values_mut() {
            try_order(
                order,
                Side::Sell,
                book,
                contiguous_previous,
                &mut bids,
                policy,
                &mut result,
            );
        }
        exits.retain(|_, order| order.remaining > 0);

        let buy_order = buy.as_mut().unwrap();
        let bought_before = result.bought;
        if buy_order.remaining > 0 && (!placing_buy || mode == Mode::Naive) {
            let mut asks = book.asks.clone();
            try_order(
                buy_order,
                Side::Buy,
                book,
                contiguous_previous,
                &mut asks,
                policy,
                &mut result,
            );
        }
        let new_quantity = result.bought - bought_before;
        if new_quantity > 0 {
            let exit = Order::new(book, Side::Sell, new_quantity, policy.price_step_millis);
            exits
                .entry(exit.limit)
                .and_modify(|existing| {
                    existing.remaining += new_quantity;
                    existing.ahead = existing.ahead.max(exit.ahead);
                })
                .or_insert(exit);
        }
        previous = Some(book);
        if result.bought == policy.quantity && result.inventory == 0 {
            break;
        }
    }
    result.status = match (
        result.placed_at_ms,
        result.bought,
        result.inventory,
        saw_close_window,
    ) {
        (None, _, _, _) => "no_eligible_entry",
        (_, 0, _, true) => "entry_expired",
        (_, _, 0, true) => "closed",
        (_, bought, 0, _) if bought == policy.quantity => "closed",
        (_, _, _, true) => "inventory_remaining",
        _ => "incomplete_window",
    };
    if matches!(result.status, "closed" | "entry_expired") {
        result.closed_pnl_millis = Some(result.net_cash_change_millis);
    }
    result.zero_inventory_stress_millis = result.net_cash_change_millis;
    result
}

pub fn run(request: Request) -> Result<Report> {
    request.policy.validate()?;
    if request.product_id.is_empty() || request.books.is_empty() {
        bail!("one product and at least one book are required");
    }
    for book in &request.books {
        book.validate()?;
    }
    ensure!(
        request.books.windows(2).all(|pair| {
            pair[0].source_at_ms < pair[1].source_at_ms
                && pair[0].available_at_ms <= pair[1].available_at_ms
        }),
        "books must be deduplicated and ordered by source and availability"
    );
    let scenarios = [
        Mode::Naive,
        Mode::Optimistic,
        Mode::Queue,
        Mode::QuoteCrossing,
    ]
    .into_iter()
    .map(|mode| replay(&request.books, &request.policy, mode))
    .collect();
    Ok(Report {
        product_id: request.product_id,
        policy: request.policy,
        input_books: request.books.len(),
        scenarios,
    })
}
