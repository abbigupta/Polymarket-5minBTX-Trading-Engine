#include "btcq/risk.hpp"

#include "btcq/math_engine.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace btcq {
namespace {

double round_us_fee(long double fee) {
    const long double cents = fee * 100.0L;
    const long double lower = std::floor(cents);
    const long double fraction = cents - lower;
    const long double tolerance = 8 * std::numeric_limits<double>::epsilon() * std::max(1.0L, cents);
    const bool up = fraction > 0.5L + tolerance ||
        (std::abs(fraction - 0.5L) <= tolerance && std::fmod(lower, 2.0L) != 0.0L);
    return static_cast<double>((lower + (up ? 1.0L : 0.0L)) / 100.0L);
}

}  // namespace

double polymarket_fee_per_share(double price, double fee_rate) {
    if (!std::isfinite(price) || price < 0.0 || price > 1.0 ||
        !std::isfinite(fee_rate) || fee_rate < 0.0) {
        throw std::invalid_argument("invalid fee input");
    }
    return std::round(fee_rate * price * (1.0 - price) * 100'000.0) / 100'000.0;
}

TradeAnalytics analyze_trade(double probability, double price, double quantity,
                             double fee_rate, double slippage_per_share,
                             double bankroll, double kelly_multiplier,
                             double maximum_exposure) {
    if (!std::isfinite(quantity) || quantity < 0.0 ||
        !std::isfinite(bankroll) || bankroll < 0.0 ||
        !std::isfinite(kelly_multiplier) || kelly_multiplier < 0.0 ||
        !std::isfinite(maximum_exposure) || maximum_exposure < 0.0) {
        throw std::invalid_argument("invalid trade sizing input");
    }
    const double fee = polymarket_fee_per_share(price, fee_rate);
    const double net_ev = expected_value(probability, price, fee, slippage_per_share);
    const double cost = price + fee + slippage_per_share;
    const double full_kelly = kelly_cost_fraction(probability, price, fee, slippage_per_share);
    const double selected_kelly = std::clamp(full_kelly * kelly_multiplier, 0.0, 1.0);
    const double capital = std::min(bankroll * selected_kelly, maximum_exposure);
    return {probability,
            price,
            quantity,
            fee,
            slippage_per_share,
            probability - price,
            net_ev,
            cost,
            quantity * std::max(0.0, 1.0 - cost),
            quantity * cost,
            quantity * net_ev,
            cost == 0.0 ? 0.0 : net_ev / cost,
            full_kelly,
            selected_kelly,
            cost == 0.0 ? 0.0 : capital / cost};
}

BudgetScenario analyze_budget(double budget, double probability,
                              const std::vector<Level>& asks, double fee_rate) {
    if (!std::isfinite(budget) || budget < 0.0 ||
        (!std::isnan(probability) &&
         (!std::isfinite(probability) || probability < 0.0 || probability > 1.0)) ||
        !std::isfinite(fee_rate) || fee_rate < 0.0) {
        throw std::invalid_argument("invalid budget scenario input");
    }
    double remaining = budget;
    double shares = 0.0;
    double price_notional = 0.0;
    double fees = 0.0;
    double worst_price = std::numeric_limits<double>::quiet_NaN();
    for (const auto& level : asks) {
        if (!std::isfinite(level.price) || level.price <= 0.0 || level.price > 1.0 ||
            !std::isfinite(level.size) || level.size < 0.0) {
            throw std::invalid_argument("invalid ask level");
        }
        const double fee = polymarket_fee_per_share(level.price, fee_rate);
        const double unit_cost = level.price + fee;
        const double quantity = std::min(level.size, remaining / unit_cost);
        if (quantity <= 0.0) continue;
        shares += quantity;
        price_notional += quantity * level.price;
        fees += quantity * fee;
        remaining -= quantity * unit_cost;
        worst_price = level.price;
        if (remaining <= 1e-9) {
            remaining = 0.0;
            break;
        }
    }
    const double deployed = budget - remaining;
    const double average = shares == 0.0
        ? std::numeric_limits<double>::quiet_NaN() : price_notional / shares;
    const double expected = std::isnan(probability)
        ? std::numeric_limits<double>::quiet_NaN() : probability * shares - deployed;
    return {budget, deployed, remaining, shares, average, worst_price, fees, shares,
            shares - deployed, deployed, expected,
            deployed == 0.0 ? std::numeric_limits<double>::quiet_NaN() : expected / deployed,
            remaining <= 1e-9};
}

ExitScenario analyze_exit(double quantity, double remaining_cost_basis,
                          const std::vector<Level>& bids, double fee_rate,
                          bool us_fee_rounding) {
    if (!std::isfinite(quantity) || quantity <= 0.0 ||
        !std::isfinite(remaining_cost_basis) || remaining_cost_basis < 0.0 ||
        !std::isfinite(fee_rate) || fee_rate < 0.0) {
        throw std::invalid_argument("invalid exit scenario input");
    }
    auto levels = bids;
    for (const auto& level : levels) {
        if (!std::isfinite(level.price) || level.price < 0.0 || level.price > 1.0 ||
            !std::isfinite(level.size) || level.size < 0.0) {
            throw std::invalid_argument("invalid bid level");
        }
    }
    std::sort(levels.begin(), levels.end(),
              [](const Level& a, const Level& b) { return a.price > b.price; });
    double remaining = quantity;
    double gross = 0.0;
    double fees = 0.0;
    long double raw_us_fees = 0.0L;
    for (const auto& level : levels) {
        const double fill = std::min(remaining, level.size);
        if (fill == 0.0) continue;
        gross += fill * level.price;
        if (us_fee_rounding) {
            raw_us_fees += static_cast<long double>(fill) * fee_rate * level.price * (1.0L - level.price);
        } else {
            fees += fill * polymarket_fee_per_share(level.price, fee_rate);
        }
        remaining -= fill;
        if (remaining <= 1e-12) break;
    }
    const double filled = quantity - remaining;
    if (us_fee_rounding) fees = round_us_fee(raw_us_fees);
    const double cost = remaining_cost_basis * filled / quantity;
    const double net = gross - fees;
    const double profit = net - cost;
    return {quantity, filled, gross, fees, net, cost, profit,
            cost == 0.0 ? std::numeric_limits<double>::quiet_NaN() : profit / cost,
            remaining <= 1e-12};
}

}  // namespace btcq
