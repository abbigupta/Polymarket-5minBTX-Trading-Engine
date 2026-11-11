#pragma once

#include "btcq/orderbook.hpp"

#include <vector>

namespace btcq {

struct TradeAnalytics {
    double probability;
    double price;
    double quantity;
    double fee_per_share;
    double slippage_per_share;
    double gross_ev_per_share;
    double net_ev_per_share;
    double break_even_probability;
    double max_profit;
    double max_loss;
    double expected_profit;
    double expected_roi;
    double full_kelly;
    double selected_kelly;
    double suggested_quantity;
};

struct BudgetScenario {
    double budget;
    double deployed;
    double unspent;
    double shares;
    double average_price;
    double worst_price;
    double fees;
    double payout_if_win;
    double profit_if_win;
    double loss_if_lose;
    double expected_profit;
    double expected_roi;
    bool full_budget_executable;
};

struct ExitScenario {
    double requested_shares;
    double filled_shares;
    double gross_proceeds;
    double fees;
    double net_proceeds;
    double cost_basis_for_filled;
    double profit;
    double return_fraction;
    bool complete;
};

double polymarket_fee_per_share(double price, double fee_rate);
TradeAnalytics analyze_trade(double probability, double price, double quantity,
                             double fee_rate, double slippage_per_share,
                             double bankroll, double kelly_multiplier,
                             double maximum_exposure);
BudgetScenario analyze_budget(double budget, double probability,
                              const std::vector<Level>& asks, double fee_rate);
// US uses the aggregate fee cap; resting-order fill partitions may lower actual fees.
ExitScenario analyze_exit(double quantity, double remaining_cost_basis,
                          const std::vector<Level>& bids, double fee_rate,
                          bool us_fee_rounding = false);

}  // namespace btcq
