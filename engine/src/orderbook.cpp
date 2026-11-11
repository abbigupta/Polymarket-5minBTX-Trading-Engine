#include "btcq/orderbook.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace btcq {
namespace {

void validate_level(double price, double size) {
    if (!std::isfinite(price) || price < 0.0 || price > 1.0 ||
        !std::isfinite(size) || size < 0.0) {
        throw std::invalid_argument("invalid order-book level");
    }
}

double nan() { return std::numeric_limits<double>::quiet_NaN(); }

}  // namespace

void OrderBook::set_snapshot(const std::vector<Level>& bids, const std::vector<Level>& asks,
                             std::int64_t timestamp_ms) {
    std::scoped_lock lock(mutex_);
    bids_.clear();
    asks_.clear();
    for (const auto& level : bids) {
        validate_level(level.price, level.size);
        if (level.size > 0.0) bids_[level.price] = level.size;
    }
    for (const auto& level : asks) {
        validate_level(level.price, level.size);
        if (level.size > 0.0) asks_[level.price] = level.size;
    }
    timestamp_ms_ = timestamp_ms;
}

void OrderBook::apply_update(bool bid, double price, double size, std::int64_t timestamp_ms) {
    validate_level(price, size);
    std::scoped_lock lock(mutex_);
    if (bid) {
        if (size == 0.0) bids_.erase(price); else bids_[price] = size;
    } else {
        if (size == 0.0) asks_.erase(price); else asks_[price] = size;
    }
    timestamp_ms_ = std::max(timestamp_ms_, timestamp_ms);
}

void OrderBook::record_trade(bool aggressive_buy, double size) {
    if (!std::isfinite(size) || size < 0.0) throw std::invalid_argument("invalid trade size");
    std::scoped_lock lock(mutex_);
    if (aggressive_buy) aggressive_buy_volume_ += size;
    else aggressive_sell_volume_ += size;
}

OrderBookSnapshot OrderBook::snapshot(std::size_t depth) const {
    std::scoped_lock lock(mutex_);
    OrderBookSnapshot result{};
    result.timestamp_ms = timestamp_ms_;
    for (const auto& [price, size] : bids_) {
        if (result.bids.size() >= depth) break;
        result.bids.push_back({price, size});
        result.bid_depth += size;
    }
    for (const auto& [price, size] : asks_) {
        if (result.asks.size() >= depth) break;
        result.asks.push_back({price, size});
        result.ask_depth += size;
    }
    result.best_bid = result.bids.empty() ? nan() : result.bids.front().price;
    result.best_ask = result.asks.empty() ? nan() : result.asks.front().price;
    result.midpoint = (!result.bids.empty() && !result.asks.empty())
                          ? 0.5 * (result.best_bid + result.best_ask) : nan();
    result.spread = std::isfinite(result.midpoint) ? result.best_ask - result.best_bid : nan();
    result.relative_spread = std::isfinite(result.midpoint) && result.midpoint != 0.0
                                 ? result.spread / result.midpoint : nan();
    const double total_depth = result.bid_depth + result.ask_depth;
    result.imbalance = total_depth == 0.0 ? 0.0
                                         : (result.bid_depth - result.ask_depth) / total_depth;
    if (!result.bids.empty() && !result.asks.empty()) {
        const double top_total = result.bids.front().size + result.asks.front().size;
        result.microprice = top_total == 0.0 ? result.midpoint
            : (result.best_ask * result.bids.front().size +
               result.best_bid * result.asks.front().size) / top_total;
    } else {
        result.microprice = nan();
    }
    const double trade_total = aggressive_buy_volume_ + aggressive_sell_volume_;
    result.trade_flow_imbalance = trade_total == 0.0 ? 0.0
        : (aggressive_buy_volume_ - aggressive_sell_volume_) / trade_total;
    return result;
}

ExecutionEstimate OrderBook::estimate_execution(bool buy, double size) const {
    if (!std::isfinite(size) || size <= 0.0) throw std::invalid_argument("size must be positive");
    std::scoped_lock lock(mutex_);
    double remaining = size;
    double notional = 0.0;
    double best = nan();
    if (buy) {
        if (!asks_.empty()) best = asks_.begin()->first;
        for (const auto& [price, available] : asks_) {
            const double fill = std::min(remaining, available);
            notional += fill * price;
            remaining -= fill;
            if (remaining <= 1e-12) break;
        }
    } else {
        if (!bids_.empty()) best = bids_.begin()->first;
        for (const auto& [price, available] : bids_) {
            const double fill = std::min(remaining, available);
            notional += fill * price;
            remaining -= fill;
            if (remaining <= 1e-12) break;
        }
    }
    const double filled = size - remaining;
    const double average = filled == 0.0 ? nan() : notional / filled;
    const double slippage = !std::isfinite(average) || !std::isfinite(best)
                                ? nan() : (buy ? average - best : best - average);
    return {size, filled, average, slippage, remaining <= 1e-12};
}

void OrderBook::clear() {
    std::scoped_lock lock(mutex_);
    bids_.clear();
    asks_.clear();
    aggressive_buy_volume_ = 0.0;
    aggressive_sell_volume_ = 0.0;
    timestamp_ms_ = 0;
}

}  // namespace btcq
