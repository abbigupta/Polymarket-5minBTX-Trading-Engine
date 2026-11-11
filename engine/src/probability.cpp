#include "btcq/probability.hpp"

#include "btcq/math_engine.hpp"

#include <algorithm>
#include <cmath>
#include <random>
#include <stdexcept>

namespace btcq {
namespace {

double quantile(const std::vector<double>& sorted, double probability) {
    const double position = probability * static_cast<double>(sorted.size() - 1);
    const auto lower = static_cast<std::size_t>(position);
    const auto upper = std::min(lower + 1, sorted.size() - 1);
    const double weight = position - static_cast<double>(lower);
    return sorted[lower] * (1.0 - weight) + sorted[upper] * weight;
}

void validate(double spot, double threshold, double seconds_remaining, double volatility) {
    if (!std::isfinite(spot) || !std::isfinite(threshold) || spot <= 0.0 || threshold <= 0.0 ||
        !std::isfinite(seconds_remaining) || seconds_remaining < 0.0 ||
        !std::isfinite(volatility) || volatility < 0.0) {
        throw std::invalid_argument("invalid probability input");
    }
}

}  // namespace

MonteCarloResult monte_carlo_gbm(double spot, double threshold, double seconds_remaining,
                                 double annual_volatility, double annual_drift,
                                 std::uint64_t paths, std::uint64_t steps,
                                 std::uint64_t seed) {
    validate(spot, threshold, seconds_remaining, annual_volatility);
    if (!std::isfinite(annual_drift) || paths == 0 || steps == 0) {
        throw std::invalid_argument("paths and steps must be positive and drift must be finite");
    }

    const double years = seconds_remaining / seconds_per_year;
    const double dt = years / static_cast<double>(steps);
    const double step_drift = (annual_drift - 0.5 * annual_volatility * annual_volatility) * dt;
    const double step_diffusion = annual_volatility * std::sqrt(dt);
    std::mt19937_64 generator(seed);
    std::normal_distribution<double> normal(0.0, 1.0);
    std::vector<double> terminal_prices;
    terminal_prices.reserve(paths);
    std::uint64_t wins = 0;
    double sum = 0.0;

    for (std::uint64_t path = 0; path < paths; ++path) {
        double log_price = std::log(spot);
        for (std::uint64_t step = 0; step < steps; ++step) {
            log_price += step_drift + step_diffusion * normal(generator);
        }
        const double terminal = std::exp(log_price);
        terminal_prices.push_back(terminal);
        sum += terminal;
        if (terminal >= threshold) ++wins;
    }

    std::sort(terminal_prices.begin(), terminal_prices.end());
    const double probability = static_cast<double>(wins) / static_cast<double>(paths);
    const double standard_error = std::sqrt(probability * (1.0 - probability) /
                                            static_cast<double>(paths));
    return {probability,
            1.0 - probability,
            sum / static_cast<double>(paths),
            quantile(terminal_prices, 0.05),
            quantile(terminal_prices, 0.50),
            quantile(terminal_prices, 0.95),
            standard_error,
            std::max(0.0, probability - 1.96 * standard_error),
            std::min(1.0, probability + 1.96 * standard_error),
            paths,
            steps,
            seed};
}

ProbabilityGreeks probability_greeks(double spot, double threshold, double seconds_remaining,
                                     double annual_volatility, double annual_drift) {
    validate(spot, threshold, seconds_remaining, annual_volatility);
    if (seconds_remaining == 0.0 || annual_volatility == 0.0) return {0.0, 0.0, 0.0, 0.0};

    const double years = seconds_remaining / seconds_per_year;
    const double root_time = std::sqrt(years);
    const double sigma_root_time = annual_volatility * root_time;
    const double log_moneyness = std::log(spot / threshold);
    const double d = (log_moneyness +
                      (annual_drift - 0.5 * annual_volatility * annual_volatility) * years) /
                     sigma_root_time;
    const double density = std::exp(-0.5 * d * d) / std::sqrt(2.0 * std::acos(-1.0));
    const double delta = density / (spot * sigma_root_time);
    const double gamma = -density / (spot * spot) *
                         (d / (sigma_root_time * sigma_root_time) + 1.0 / sigma_root_time);
    const double d_sigma = -(log_moneyness + annual_drift * years) /
                               (annual_volatility * annual_volatility * root_time) -
                           0.5 * root_time;
    const double d_time = -0.5 * log_moneyness /
                              (annual_volatility * std::pow(years, 1.5)) +
                          0.5 * (annual_drift - 0.5 * annual_volatility * annual_volatility) /
                              (annual_volatility * root_time);
    return {delta, gamma, density * d_sigma, density * d_time / seconds_per_year};
}

}  // namespace btcq
