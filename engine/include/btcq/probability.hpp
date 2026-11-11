#pragma once

#include <cstdint>
#include <vector>

namespace btcq {

struct MonteCarloResult {
    double probability_up;
    double probability_down;
    double expected_terminal_price;
    double quantile_05;
    double quantile_50;
    double quantile_95;
    double sampling_standard_error;
    double confidence_low;
    double confidence_high;
    std::uint64_t paths;
    std::uint64_t steps;
    std::uint64_t seed;
};

struct ProbabilityGreeks {
    double delta;
    double gamma;
    double vega;
    double remaining_time_sensitivity;
};

MonteCarloResult monte_carlo_gbm(double spot, double threshold, double seconds_remaining,
                                 double annual_volatility, double annual_drift,
                                 std::uint64_t paths = 20'000,
                                 std::uint64_t steps = 60,
                                 std::uint64_t seed = 7);
ProbabilityGreeks probability_greeks(double spot, double threshold, double seconds_remaining,
                                     double annual_volatility, double annual_drift = 0.0);

}  // namespace btcq
