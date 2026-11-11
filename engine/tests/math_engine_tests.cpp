#include "btcq/math_engine.hpp"
#include "btcq/orderbook.hpp"
#include "btcq/probability.hpp"
#include "btcq/risk.hpp"

#include <cmath>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {

void check_close(double actual, double expected, double tolerance, const char* label) {
    if (std::abs(actual - expected) > tolerance) {
        throw std::runtime_error(std::string{label} + ": expected " +
                                 std::to_string(expected) + ", got " + std::to_string(actual));
    }
}

}  // namespace

int main() {
    using btcq::Sample;

    check_close(btcq::log_return(100.0, 110.0), std::log(1.1), 1e-14, "log return");
    check_close(btcq::velocity({100.0, 10.0}, {106.0, 12.0}), 3.0, 1e-14, "velocity");
    const std::vector<Sample> upward{{100.0, 0.0}, {104.0, 2.0}, {108.0, 4.0}};
    const auto crossing = btcq::project_velocity_crossing(upward, 110.0, 2.0);
    check_close(crossing.window_start_price, 102.0, 1e-14, "interpolated 3s boundary");
    check_close(crossing.average_velocity, 2.0, 1e-14, "3s average velocity");
    check_close(crossing.projected_price, 112.0, 1e-14, "constant velocity projection");
    check_close(crossing.seconds_to_cross, 1.0, 1e-14, "crossing time");
    if (!crossing.crosses_before_expiry ||
        btcq::project_velocity_crossing(upward, 110.0, 1.0).crosses_before_expiry ||
        btcq::project_velocity_crossing(upward, 108.0, 0.0).crosses_before_expiry) {
        throw std::runtime_error("crossing must be strictly before expiry");
    }
    const auto downward = btcq::project_velocity_crossing(
        {{110.0, 0.0}, {106.0, 2.0}, {102.0, 4.0}}, 100.0, 2.0);
    check_close(downward.average_velocity, -2.0, 1e-14, "downward 3s velocity");
    if (!downward.crosses_before_expiry) {
        throw std::runtime_error("downward crossing was not detected");
    }
    const auto away = btcq::project_velocity_crossing(upward, 100.0, 2.0);
    const auto flat = btcq::project_velocity_crossing({{100.0, 0.0}, {100.0, 3.0}}, 110.0, 2.0);
    if (!std::isnan(away.seconds_to_cross) || !std::isnan(flat.seconds_to_cross) ||
        away.crosses_before_expiry || flat.crosses_before_expiry) {
        throw std::runtime_error("flat and moving-away paths cannot cross the target");
    }
    bool rejected_short_window = false;
    try {
        static_cast<void>(btcq::project_velocity_crossing({{100.0, 0.0}, {104.0, 2.0}}, 110.0, 2.0));
    } catch (const std::invalid_argument&) {
        rejected_short_window = true;
    }
    if (!rejected_short_window) throw std::runtime_error("incomplete 3s window was accepted");
    check_close(btcq::acceleration({100.0, 0.0}, {102.0, 2.0}, {108.0, 4.0}),
                1.0, 1e-14, "acceleration");

    const std::vector<Sample> volatility_samples{
        {100.0, 0.0}, {100.0 * std::exp(0.01), 1.0}, {100.0 * std::exp(0.02), 2.0}};
    check_close(btcq::annualized_realized_volatility(volatility_samples),
                std::sqrt(0.0002 * btcq::seconds_per_year / 2.0), 1e-10,
                "annualized volatility");

    check_close(btcq::gbm_up_probability(100.0, 100.0, btcq::seconds_per_year, 0.2),
                0.460172162722971, 1e-12, "GBM probability");
    check_close(btcq::expected_value(0.62, 0.55, 0.01, 0.005), 0.055, 1e-14,
                "expected value");
    check_close(btcq::kelly_cost_fraction(0.62, 0.55, 0.01, 0.005),
                0.055 / 0.435, 1e-14, "Kelly fraction");

    const auto metrics = btcq::analyze({{100.0, 0.0}, {102.0, 2.0}, {108.0, 4.0}});
    if (metrics.size() < 12) {
        throw std::runtime_error("analysis trace is incomplete");
    }

    check_close(btcq::rolling_median({4.0, 1.0, 3.0, 2.0}), 2.5, 1e-14, "median");
    check_close(btcq::autocorrelation({1.0, 2.0, 3.0}, 1), 0.0, 1e-14,
                "autocorrelation");
    check_close(btcq::moving_average_slope({{100.0, 0.0}, {104.0, 2.0}, {108.0, 4.0}}),
                2.0, 1e-14, "moving average slope");
    check_close(btcq::parkinson_annualized_volatility({110.0}, {100.0}, 60.0),
                std::sqrt(std::pow(std::log(1.1), 2) /
                          (4.0 * std::log(2.0)) * btcq::seconds_per_year / 60.0),
                1e-12, "Parkinson volatility");

    const auto simulation = btcq::monte_carlo_gbm(100.0, 100.0, btcq::seconds_per_year,
                                                    0.2, 0.0, 50'000, 12, 42);
    check_close(simulation.probability_up, 0.460172, 0.006, "Monte Carlo probability");
    const auto repeat = btcq::monte_carlo_gbm(100.0, 100.0, btcq::seconds_per_year,
                                               0.2, 0.0, 50'000, 12, 42);
    check_close(simulation.probability_up, repeat.probability_up, 0.0,
                "Monte Carlo reproducibility");

    btcq::OrderBook book;
    book.set_snapshot({{0.50, 10.0}, {0.49, 20.0}},
                      {{0.52, 5.0}, {0.53, 10.0}}, 1000);
    const auto book_snapshot = book.snapshot();
    check_close(book_snapshot.imbalance, 15.0 / 45.0, 1e-14, "book imbalance");

    const auto budget = btcq::analyze_budget(
        10.0, 0.60, {{0.50, 10.0}, {0.55, 20.0}}, 0.07);
    if (budget.shares <= 18.0 || budget.shares >= 20.0) {
        throw std::runtime_error("budget shares are outside expected range");
    }
    check_close(budget.deployed, 10.0, 1e-9, "budget deployed");
    if (budget.profit_if_win <= 8.0 || !std::isfinite(budget.expected_profit)) {
        throw std::runtime_error("budget return scenario is invalid");
    }
    const auto execution = book.estimate_execution(true, 10.0);
    check_close(execution.average_price, 0.525, 1e-14, "execution price");
    if (!execution.complete) throw std::runtime_error("execution should be complete");

    check_close(btcq::polymarket_fee_per_share(0.50, 0.07), 0.0175, 1e-14,
                "fee calculation");
    const auto trade = btcq::analyze_trade(0.65, 0.50, 10.0, 0.07, 0.005,
                                            1'000.0, 0.5, 100.0);
    check_close(trade.net_ev_per_share, 0.1275, 1e-14, "trade EV");

    const auto exit = btcq::analyze_exit(10.0, 4.0, {{0.50, 8.0}, {0.60, 3.0}}, 0.07);
    check_close(exit.gross_proceeds, 5.30, 1e-14, "exit walks best bids first");
    check_close(exit.fees, 0.1729, 1e-14, "exit fees");
    check_close(exit.profit, 1.1271, 1e-14, "sell now profit");
    check_close(exit.return_fraction, 1.1271 / 4.0, 1e-14, "sell now return");
    if (!exit.complete) throw std::runtime_error("full exit was marked partial");
    const auto loss = btcq::analyze_exit(10.0, 6.0, {{0.50, 10.0}}, 0.0);
    check_close(loss.profit, -1.0, 1e-14, "sell now loss");
    const auto partial = btcq::analyze_exit(10.0, 4.0, {{0.50, 2.0}}, 0.0);
    check_close(partial.filled_shares, 2.0, 1e-14, "partial exit quantity");
    check_close(partial.cost_basis_for_filled, 0.8, 1e-14, "partial exit allocated basis");
    check_close(partial.profit, 0.2, 1e-14, "partial exit profit");
    if (partial.complete) throw std::runtime_error("partial exit was marked complete");
    const auto zero_basis = btcq::analyze_exit(1.0, 0.0, {{0.50, 1.0}}, 0.0);
    if (!std::isnan(zero_basis.return_fraction)) throw std::runtime_error("zero basis return must be undefined");
    const auto no_depth = btcq::analyze_exit(1.0, 0.4, {}, 0.0);
    if (no_depth.complete || no_depth.filled_shares != 0.0 || no_depth.profit != 0.0) {
        throw std::runtime_error("empty exit depth is not an executable gain or loss");
    }
    check_close(btcq::analyze_exit(1.0, 0.4, {{0.5, 1.0}}, 0.02, true).fees,
                0.0, 1e-14, "US half cent ties to even zero");
    check_close(btcq::analyze_exit(1.0, 0.4, {{0.5, 1.0}}, 0.06, true).fees,
                0.02, 1e-14, "US one and half cents ties to even two");
    check_close(btcq::analyze_exit(1.0, 0.4, {{0.5, 1.0}}, 0.10, true).fees,
                0.02, 1e-14, "US two and half cents ties to even two");
    check_close(btcq::analyze_exit(2.0, 0.4, {{0.5, 1.0}, {0.4, 1.0}}, 0.02, true).fees,
                0.01, 1e-14, "US fee cap rounds the aggregate once");
    const auto us_exit = btcq::analyze_exit(2.46, 0.9994, {{0.39, 10.0}}, 0.0695, true);
    check_close(us_exit.fees, 0.04, 1e-14, "US actual exit fee example");
    check_close(us_exit.net_proceeds, 0.9194, 1e-14, "US exit net proceeds");
    check_close(us_exit.profit, -0.08, 1e-14, "US exit profit after fee");
    check_close(us_exit.return_fraction, -0.08 / 0.9994, 1e-14, "US exit return after fee");
    bool rejected_bad_exit = false;
    try {
        static_cast<void>(btcq::analyze_exit(1.0, 0.4, {{1.01, 1.0}}, 0.07));
    } catch (const std::invalid_argument&) {
        rejected_bad_exit = true;
    }
    if (!rejected_bad_exit) throw std::runtime_error("invalid exit book was accepted");
    bool rejected_bad_exit_fee = false;
    try {
        static_cast<void>(btcq::analyze_exit(1.0, 0.4, {{0.50, 1.0}}, -0.01));
    } catch (const std::invalid_argument&) {
        rejected_bad_exit_fee = true;
    }
    if (!rejected_bad_exit_fee) throw std::runtime_error("invalid exit fee was accepted");

    bool rejected_bad_time = false;
    try {
        static_cast<void>(btcq::velocity({100.0, 2.0}, {101.0, 2.0}));
    } catch (const std::invalid_argument&) {
        rejected_bad_time = true;
    }
    if (!rejected_bad_time) {
        throw std::runtime_error("duplicate timestamps were accepted");
    }

    std::cout << "math_engine_tests: passed\n";
}
