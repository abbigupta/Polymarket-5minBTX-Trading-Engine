#pragma once

#include <cstdint>
#include <map>
#include <mutex>
#include <string>
#include <vector>

namespace btcq {

struct Level {
    double price;
    double size;
};

struct ExecutionEstimate {
    double requested_size;
    double filled_size;
    double average_price;
    double slippage;
    bool complete;
};

struct OrderBookSnapshot {
    std::vector<Level> bids;
    std::vector<Level> asks;
    double best_bid;
    double best_ask;
    double midpoint;
    double spread;
    double relative_spread;
    double bid_depth;
    double ask_depth;
    double imbalance;
    double microprice;
    double trade_flow_imbalance;
    std::int64_t timestamp_ms;
};

class OrderBook {
public:
    void set_snapshot(const std::vector<Level>& bids, const std::vector<Level>& asks,
                      std::int64_t timestamp_ms);
    void apply_update(bool bid, double price, double size, std::int64_t timestamp_ms);
    void record_trade(bool aggressive_buy, double size);
    OrderBookSnapshot snapshot(std::size_t depth = 10) const;
    ExecutionEstimate estimate_execution(bool buy, double size) const;
    void clear();

private:
    mutable std::mutex mutex_;
    std::map<double, double, std::greater<double>> bids_;
    std::map<double, double> asks_;
    double aggressive_buy_volume_{0.0};
    double aggressive_sell_volume_{0.0};
    std::int64_t timestamp_ms_{0};
};

}  // namespace btcq
