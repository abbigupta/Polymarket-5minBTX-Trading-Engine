#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace btcq {

constexpr double seconds_per_year = 31'557'600.0;

struct Sample {
    double price;
    double timestamp_seconds;
};

struct VelocityProjection {
    double window_seconds;
    double window_start_timestamp_seconds;
    double window_start_price;
    double current_price;
    double current_timestamp_seconds;
    double average_velocity;
    double threshold;
    double seconds_remaining;
    double projected_price;
    double seconds_to_cross;
    bool crosses_before_expiry;
};

struct MetricTrace {
    std::string name;
    double value;
    std::string units;
    std::string formula;
    std::vector<std::pair<std::string, double>> inputs;
    std::string lookback;
    std::int64_t source_timestamp_ms;
    std::int64_t calculation_timestamp_ms;
    std::string data_source;
    std::string assumptions;
    std::string data_quality;
    int precision{15};
};

double log_return(double previous_price, double current_price);
double rolling_mean(const std::vector<double>& values);
double rolling_median(std::vector<double> values);
double exponential_moving_average(const std::vector<double>& values, double alpha);
double weighted_moving_average(const std::vector<double>& values);
double sample_standard_deviation(const std::vector<double>& values);
double return_skewness(const std::vector<double>& values);
double excess_kurtosis(const std::vector<double>& values);
double autocorrelation(const std::vector<double>& values, std::size_t lag = 1);
double moving_average_slope(const std::vector<Sample>& samples);
double ewma_annualized_volatility(const std::vector<Sample>& samples, double decay = 0.94);
double parkinson_annualized_volatility(const std::vector<double>& highs,
                                      const std::vector<double>& lows,
                                      double interval_seconds);
double velocity(const Sample& previous, const Sample& current);
// Interpolate the exact window boundary, then hold its average USD/s velocity constant.
VelocityProjection project_velocity_crossing(const std::vector<Sample>& samples,
                                            double threshold, double seconds_remaining,
                                            double window_seconds = 3.0);
double acceleration(const Sample& first, const Sample& second, const Sample& third);
double annualized_realized_volatility(const std::vector<Sample>& samples);
double gbm_up_probability(double spot, double threshold, double seconds_remaining,
                          double annual_volatility, double annual_drift = 0.0);
double expected_value(double win_probability, double executable_price,
                      double fee_per_share, double slippage_per_share);
double kelly_cost_fraction(double win_probability, double executable_price,
                           double fee_per_share, double slippage_per_share);

std::vector<MetricTrace> analyze(const std::vector<Sample>& samples,
                                 const std::string& data_source = "price stream",
                                 const std::string& data_quality = "observed");
MetricTrace probability_trace(double spot, double threshold, double seconds_remaining,
                              double annual_volatility, double annual_drift,
                              std::int64_t source_timestamp_ms,
                              const std::string& data_source = "settlement feed",
                              const std::string& data_quality = "observed");
MetricTrace expected_value_trace(double win_probability, double executable_price,
                                 double fee_per_share, double slippage_per_share,
                                 std::int64_t source_timestamp_ms,
                                 const std::string& data_source = "order book",
                                 const std::string& data_quality = "observed");

}  // namespace btcq
