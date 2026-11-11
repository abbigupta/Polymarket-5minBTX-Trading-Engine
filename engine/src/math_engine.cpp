#include "btcq/math_engine.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>

namespace btcq {
namespace {

std::int64_t now_ms() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

void require_finite(double value, const char* name) {
    if (!std::isfinite(value)) {
        throw std::invalid_argument(std::string{name} + " must be finite");
    }
}

void require_price(double value, const char* name) {
    require_finite(value, name);
    if (value <= 0.0) {
        throw std::invalid_argument(std::string{name} + " must be positive");
    }
}

void validate_samples(const std::vector<Sample>& samples, std::size_t minimum) {
    if (samples.size() < minimum) {
        throw std::invalid_argument("not enough samples");
    }
    for (std::size_t i = 0; i < samples.size(); ++i) {
        require_price(samples[i].price, "price");
        require_finite(samples[i].timestamp_seconds, "timestamp");
        if (i > 0 && samples[i].timestamp_seconds <= samples[i - 1].timestamp_seconds) {
            throw std::invalid_argument("timestamps must be strictly increasing");
        }
    }
}

MetricTrace trace(std::string name, double value, std::string units, std::string formula,
                  std::vector<std::pair<std::string, double>> inputs, std::string lookback,
                  std::int64_t source_ms, std::string assumptions = {},
                  std::string data_source = "price stream",
                  std::string data_quality = "observed") {
    return {std::move(name), value, std::move(units), std::move(formula), std::move(inputs),
            std::move(lookback), source_ms, now_ms(), std::move(data_source),
            std::move(assumptions), std::move(data_quality), 15};
}

}  // namespace

double log_return(double previous_price, double current_price) {
    require_price(previous_price, "previous_price");
    require_price(current_price, "current_price");
    return std::log(current_price / previous_price);
}

double rolling_mean(const std::vector<double>& values) {
    if (values.empty()) {
        throw std::invalid_argument("values must not be empty");
    }
    for (double value : values) require_finite(value, "value");
    return std::accumulate(values.begin(), values.end(), 0.0) / values.size();
}

double rolling_median(std::vector<double> values) {
    if (values.empty()) {
        throw std::invalid_argument("values must not be empty");
    }
    for (double value : values) require_finite(value, "value");
    const auto middle = values.begin() + static_cast<std::ptrdiff_t>(values.size() / 2);
    std::nth_element(values.begin(), middle, values.end());
    if (values.size() % 2 == 1) return *middle;
    return (*middle + *std::max_element(values.begin(), middle)) * 0.5;
}

double exponential_moving_average(const std::vector<double>& values, double alpha) {
    if (values.empty() || !std::isfinite(alpha) || alpha <= 0.0 || alpha > 1.0) {
        throw std::invalid_argument("values must be non-empty and alpha must be in (0, 1]");
    }
    double result = values.front();
    require_finite(result, "value");
    for (std::size_t i = 1; i < values.size(); ++i) {
        require_finite(values[i], "value");
        result = alpha * values[i] + (1.0 - alpha) * result;
    }
    return result;
}

double weighted_moving_average(const std::vector<double>& values) {
    if (values.empty()) throw std::invalid_argument("values must not be empty");
    double weighted = 0.0;
    double weights = 0.0;
    for (std::size_t i = 0; i < values.size(); ++i) {
        require_finite(values[i], "value");
        const double weight = static_cast<double>(i + 1);
        weighted += weight * values[i];
        weights += weight;
    }
    return weighted / weights;
}

double sample_standard_deviation(const std::vector<double>& values) {
    if (values.size() < 2) throw std::invalid_argument("at least two values are required");
    const double mean = rolling_mean(values);
    double sum = 0.0;
    for (double value : values) sum += (value - mean) * (value - mean);
    return std::sqrt(sum / static_cast<double>(values.size() - 1));
}

double return_skewness(const std::vector<double>& values) {
    if (values.size() < 3) throw std::invalid_argument("at least three values are required");
    const double mean = rolling_mean(values);
    double m2 = 0.0;
    double m3 = 0.0;
    for (double value : values) {
        const double delta = value - mean;
        m2 += delta * delta;
        m3 += delta * delta * delta;
    }
    m2 /= values.size();
    m3 /= values.size();
    return m2 == 0.0 ? 0.0 : m3 / std::pow(m2, 1.5);
}

double excess_kurtosis(const std::vector<double>& values) {
    if (values.size() < 4) throw std::invalid_argument("at least four values are required");
    const double mean = rolling_mean(values);
    double m2 = 0.0;
    double m4 = 0.0;
    for (double value : values) {
        const double delta2 = (value - mean) * (value - mean);
        m2 += delta2;
        m4 += delta2 * delta2;
    }
    m2 /= values.size();
    m4 /= values.size();
    return m2 == 0.0 ? 0.0 : m4 / (m2 * m2) - 3.0;
}

double autocorrelation(const std::vector<double>& values, std::size_t lag) {
    if (lag == 0 || values.size() <= lag) {
        throw std::invalid_argument("lag must be positive and smaller than the series");
    }
    const double mean = rolling_mean(values);
    double numerator = 0.0;
    double denominator = 0.0;
    for (std::size_t i = 0; i < values.size(); ++i) {
        const double centered = values[i] - mean;
        denominator += centered * centered;
        if (i >= lag) numerator += centered * (values[i - lag] - mean);
    }
    return denominator == 0.0 ? 0.0 : numerator / denominator;
}

double moving_average_slope(const std::vector<Sample>& samples) {
    validate_samples(samples, 2);
    const double origin = samples.front().timestamp_seconds;
    double mean_time = 0.0;
    double mean_price = 0.0;
    for (const auto& sample : samples) {
        mean_time += sample.timestamp_seconds - origin;
        mean_price += sample.price;
    }
    mean_time /= samples.size();
    mean_price /= samples.size();
    double covariance = 0.0;
    double time_variance = 0.0;
    for (const auto& sample : samples) {
        const double time_delta = sample.timestamp_seconds - origin - mean_time;
        covariance += time_delta * (sample.price - mean_price);
        time_variance += time_delta * time_delta;
    }
    return time_variance == 0.0 ? 0.0 : covariance / time_variance;
}

double ewma_annualized_volatility(const std::vector<Sample>& samples, double decay) {
    validate_samples(samples, 2);
    if (!std::isfinite(decay) || decay < 0.0 || decay >= 1.0) {
        throw std::invalid_argument("decay must be in [0, 1)");
    }
    double variance = 0.0;
    for (std::size_t i = 1; i < samples.size(); ++i) {
        const double value = std::log(samples[i].price / samples[i - 1].price);
        variance = i == 1 ? value * value : decay * variance + (1.0 - decay) * value * value;
    }
    const double mean_interval = (samples.back().timestamp_seconds - samples.front().timestamp_seconds) /
                                 static_cast<double>(samples.size() - 1);
    return std::sqrt(variance * seconds_per_year / mean_interval);
}

double parkinson_annualized_volatility(const std::vector<double>& highs,
                                      const std::vector<double>& lows,
                                      double interval_seconds) {
    if (highs.empty() || highs.size() != lows.size() ||
        !std::isfinite(interval_seconds) || interval_seconds <= 0.0) {
        throw std::invalid_argument("high/low vectors and interval are invalid");
    }
    double sum = 0.0;
    for (std::size_t i = 0; i < highs.size(); ++i) {
        require_price(highs[i], "high");
        require_price(lows[i], "low");
        if (highs[i] < lows[i]) throw std::invalid_argument("high must be >= low");
        const double range = std::log(highs[i] / lows[i]);
        sum += range * range;
    }
    const double per_interval_variance = sum /
        (4.0 * std::log(2.0) * static_cast<double>(highs.size()));
    return std::sqrt(per_interval_variance * seconds_per_year / interval_seconds);
}

double velocity(const Sample& previous, const Sample& current) {
    validate_samples({previous, current}, 2);
    return (current.price - previous.price) /
           (current.timestamp_seconds - previous.timestamp_seconds);
}

VelocityProjection project_velocity_crossing(const std::vector<Sample>& samples,
                                            double threshold, double seconds_remaining,
                                            double window_seconds) {
    validate_samples(samples, 2);
    require_price(threshold, "threshold");
    require_finite(seconds_remaining, "seconds_remaining");
    require_finite(window_seconds, "window_seconds");
    if (seconds_remaining < 0.0 || window_seconds <= 0.0) {
        throw std::invalid_argument("remaining time must be non-negative and window positive");
    }
    const auto& current = samples.back();
    const double start_time = current.timestamp_seconds - window_seconds;
    if (samples.front().timestamp_seconds > start_time) {
        throw std::invalid_argument("full velocity window is not available");
    }
    const auto after = std::lower_bound(
        samples.begin(), samples.end(), start_time,
        [](const Sample& sample, double time) { return sample.timestamp_seconds < time; });
    double start_price = after->price;
    if (after->timestamp_seconds > start_time) {
        const auto& before = *(after - 1);
        const double weight = (start_time - before.timestamp_seconds) /
                              (after->timestamp_seconds - before.timestamp_seconds);
        start_price = before.price + weight * (after->price - before.price);
    }
    const double average = (current.price - start_price) / window_seconds;
    const double projected = current.price + average * seconds_remaining;
    double crossing_time = std::numeric_limits<double>::quiet_NaN();
    if (average != 0.0) {
        const double candidate = (threshold - current.price) / average;
        if (candidate >= 0.0) crossing_time = candidate;
    }
    return {window_seconds, start_time, start_price, current.price, current.timestamp_seconds,
            average, threshold, seconds_remaining, projected, crossing_time,
            std::isfinite(crossing_time) && crossing_time < seconds_remaining};
}

double acceleration(const Sample& first, const Sample& second, const Sample& third) {
    validate_samples({first, second, third}, 3);
    const double dt1 = second.timestamp_seconds - first.timestamp_seconds;
    const double dt2 = third.timestamp_seconds - second.timestamp_seconds;
    const double v1 = (second.price - first.price) / dt1;
    const double v2 = (third.price - second.price) / dt2;
    return (v2 - v1) / ((dt1 + dt2) * 0.5);
}

double annualized_realized_volatility(const std::vector<Sample>& samples) {
    validate_samples(samples, 2);
    double realized_variance = 0.0;
    for (std::size_t i = 1; i < samples.size(); ++i) {
        const double value = std::log(samples[i].price / samples[i - 1].price);
        realized_variance += value * value;
    }
    const double elapsed = samples.back().timestamp_seconds - samples.front().timestamp_seconds;
    return std::sqrt(realized_variance * seconds_per_year / elapsed);
}

double gbm_up_probability(double spot, double threshold, double seconds_remaining,
                          double annual_volatility, double annual_drift) {
    require_price(spot, "spot");
    require_price(threshold, "threshold");
    require_finite(seconds_remaining, "seconds_remaining");
    require_finite(annual_volatility, "annual_volatility");
    require_finite(annual_drift, "annual_drift");
    if (seconds_remaining <= 0.0) {
        return spot >= threshold ? 1.0 : 0.0;
    }
    if (annual_volatility < 0.0) {
        throw std::invalid_argument("annual_volatility must be non-negative");
    }
    const double years = seconds_remaining / seconds_per_year;
    if (annual_volatility == 0.0) {
        return spot * std::exp(annual_drift * years) >= threshold ? 1.0 : 0.0;
    }
    const double z = (std::log(spot / threshold) +
                      (annual_drift - 0.5 * annual_volatility * annual_volatility) * years) /
                     (annual_volatility * std::sqrt(years));
    return 0.5 * std::erfc(-z / std::sqrt(2.0));
}

double expected_value(double win_probability, double executable_price,
                      double fee_per_share, double slippage_per_share) {
    for (const auto [value, name] : {
             std::pair{win_probability, "win_probability"},
             std::pair{executable_price, "executable_price"},
             std::pair{fee_per_share, "fee_per_share"},
             std::pair{slippage_per_share, "slippage_per_share"}}) {
        require_finite(value, name);
    }
    if (win_probability < 0.0 || win_probability > 1.0 || executable_price < 0.0 ||
        executable_price > 1.0 || fee_per_share < 0.0 || slippage_per_share < 0.0) {
        throw std::invalid_argument("probabilities, prices, and costs are out of range");
    }
    return win_probability - executable_price - fee_per_share - slippage_per_share;
}

double kelly_cost_fraction(double win_probability, double executable_price,
                           double fee_per_share, double slippage_per_share) {
    const double ev = expected_value(win_probability, executable_price,
                                     fee_per_share, slippage_per_share);
    const double cost = executable_price + fee_per_share + slippage_per_share;
    if (cost >= 1.0 || ev <= 0.0) {
        return 0.0;
    }
    return std::clamp(ev / (1.0 - cost), 0.0, 1.0);
}

std::vector<MetricTrace> analyze(const std::vector<Sample>& samples,
                                 const std::string& data_source,
                                 const std::string& data_quality) {
    validate_samples(samples, 3);
    const auto& a = samples[samples.size() - 3];
    const auto& b = samples[samples.size() - 2];
    const auto& c = samples.back();
    const auto source_ms = static_cast<std::int64_t>(std::llround(c.timestamp_seconds * 1000.0));
    const double change = c.price - b.price;
    std::vector<double> prices;
    std::vector<double> returns;
    prices.reserve(samples.size());
    returns.reserve(samples.size() - 1);
    for (std::size_t i = 0; i < samples.size(); ++i) {
        prices.push_back(samples[i].price);
        if (i > 0) returns.push_back(log_return(samples[i - 1].price, samples[i].price));
    }
    const double mean = rolling_mean(prices);
    const double median = rolling_median(prices);
    const double stddev = sample_standard_deviation(prices);
    const double v1 = velocity(a, b);
    const double v2 = velocity(b, c);
    const double vol = annualized_realized_volatility(samples);
    const std::string window = std::to_string(samples.size()) + " samples";

    std::vector<MetricTrace> result;
    result.reserve(16);
    result.push_back(trace("BTC Price", c.price, "USD", "observed price",
                           {{"price", c.price}}, "latest sample", source_ms, {}, data_source, data_quality));
    result.push_back(trace("Absolute Change", change, "USD", "current - previous",
                           {{"current", c.price}, {"previous", b.price}}, "last interval", source_ms, {}, data_source, data_quality));
    result.push_back(trace("Percentage Return", 100.0 * change / b.price, "%",
                           "100 * (current - previous) / previous",
                           {{"current", c.price}, {"previous", b.price}}, "last interval", source_ms, {}, data_source, data_quality));
    result.push_back(trace("Log Return", log_return(b.price, c.price), "log points",
                           "ln(current / previous)",
                           {{"current", c.price}, {"previous", b.price}}, "last interval", source_ms, {}, data_source, data_quality));
    result.push_back(trace("Rolling Mean", mean, "USD", "sum(prices) / count",
                           {{"sum", mean * samples.size()}, {"count", static_cast<double>(samples.size())}},
                           window, source_ms, {}, data_source, data_quality));
    result.push_back(trace("Rolling Median", median, "USD", "median(prices)",
                           {{"count", static_cast<double>(prices.size())}}, window, source_ms, {}, data_source, data_quality));
    result.push_back(trace("EMA", exponential_moving_average(prices, 2.0 / (prices.size() + 1.0)), "USD",
                           "EMA(alpha=2/(count+1))", {{"alpha", 2.0 / (prices.size() + 1.0)}},
                           window, source_ms, {}, data_source, data_quality));
    result.push_back(trace("WMA", weighted_moving_average(prices), "USD",
                           "sum(index_weight * price) / sum(index_weight)",
                           {{"count", static_cast<double>(prices.size())}}, window, source_ms, {}, data_source, data_quality));
    result.push_back(trace("Price Z-Score", stddev == 0.0 ? 0.0 : (c.price - mean) / stddev, "standard deviations",
                           "(current - rolling_mean) / sample_standard_deviation",
                           {{"current", c.price}, {"mean", mean}, {"sample_standard_deviation", stddev}},
                           window, source_ms, {}, data_source, data_quality));
    result.push_back(trace("Moving Average Slope", moving_average_slope(samples), "USD/s",
                           "least_squares_slope(price ~ elapsed_time)",
                           {{"count", static_cast<double>(samples.size())}}, window, source_ms,
                           "finite-window regression", data_source, data_quality));
    result.push_back(trace("Velocity", v2, "USD/s", "(current - previous) / elapsed_seconds",
                           {{"current", c.price}, {"previous", b.price},
                            {"elapsed_seconds", c.timestamp_seconds - b.timestamp_seconds}},
                           "last interval", source_ms, "finite-window estimate", data_source, data_quality));
    result.push_back(trace("Acceleration", acceleration(a, b, c), "USD/s^2",
                           "(latest_velocity - previous_velocity) / midpoint_elapsed_seconds",
                           {{"latest_velocity", v2}, {"previous_velocity", v1},
                            {"midpoint_elapsed_seconds", (c.timestamp_seconds - a.timestamp_seconds) * 0.5}},
                           "last 3 samples", source_ms, "finite-window estimate", data_source, data_quality));
    result.push_back(trace("Realized Volatility", 100.0 * vol, "% annualized",
                           "100 * sqrt(sum(log_return^2) * seconds_per_year / elapsed_seconds)",
                           {{"annualized_volatility", vol},
                            {"elapsed_seconds", c.timestamp_seconds - samples.front().timestamp_seconds}},
                           window, source_ms, "variance scales linearly with clock time; 365.25-day year", data_source, data_quality));
    result.push_back(trace("EWMA Volatility", 100.0 * ewma_annualized_volatility(samples, 0.94), "% annualized",
                           "100 * sqrt(EWMA(log_return^2) * seconds_per_year / mean_interval)",
                           {{"decay", 0.94}}, window, source_ms,
                           "variance scales linearly with time; decay is per observation", data_source, data_quality));
    if (samples.size() >= 6) {
        const auto middle = samples.begin() + static_cast<std::ptrdiff_t>(samples.size() / 2);
        std::vector<Sample> first(samples.begin(), middle + 1);
        std::vector<Sample> second(middle, samples.end());
        const double first_vol = annualized_realized_volatility(first);
        const double second_vol = annualized_realized_volatility(second);
        const double half_elapsed = second.back().timestamp_seconds - second.front().timestamp_seconds;
        result.push_back(trace("Volatility Change", 100.0 * (second_vol - first_vol), "percentage points annualized",
                               "100 * (recent_half_volatility - prior_half_volatility)",
                               {{"prior_half_volatility", first_vol}, {"recent_half_volatility", second_vol}},
                               window, source_ms, "two non-overlapping finite windows", data_source, data_quality));
        result.push_back(trace("Volatility Acceleration", 100.0 * (second_vol - first_vol) / half_elapsed,
                               "annualized percentage points/s",
                               "volatility_change / recent_half_elapsed_seconds",
                               {{"volatility_change", second_vol - first_vol}, {"elapsed_seconds", half_elapsed}},
                               window, source_ms, "finite-window estimate", data_source, data_quality));
    }
    if (samples.size() >= 4) {
        const auto& d = samples[samples.size() - 4];
        const double prior_acceleration = acceleration(d, a, b);
        const double latest_acceleration = acceleration(a, b, c);
        const double elapsed = (c.timestamp_seconds - a.timestamp_seconds) * 0.5;
        result.push_back(trace("Acceleration Change", (latest_acceleration - prior_acceleration) / elapsed,
                               "USD/s^3", "(latest_acceleration - prior_acceleration) / elapsed_seconds",
                               {{"latest_acceleration", latest_acceleration}, {"prior_acceleration", prior_acceleration},
                                {"elapsed_seconds", elapsed}}, "last 4 samples", source_ms,
                               "finite-window jerk estimate", data_source, data_quality));
    }
    if (returns.size() >= 3) {
        const double return_sd = sample_standard_deviation(returns);
        result.push_back(trace("Return Skewness", return_skewness(returns), "dimensionless",
                               "mean((return - mean)^3) / variance^(3/2)", {}, window, source_ms, {}, data_source, data_quality));
        result.push_back(trace("Return Autocorrelation", autocorrelation(returns), "correlation",
                               "lag-1 centered covariance / centered variance", {{"lag", 1.0}},
                               window, source_ms, {}, data_source, data_quality));
        result.push_back(trace("Jump Indicator", return_sd == 0.0 ? 0.0 : std::abs(returns.back()) / return_sd,
                               "return standard deviations", "abs(latest_log_return) / return_standard_deviation",
                               {{"latest_log_return", returns.back()}, {"return_standard_deviation", return_sd}},
                               window, source_ms, "heuristic, not a formal jump test", data_source, data_quality));
    }
    if (returns.size() >= 4) {
        result.push_back(trace("Excess Kurtosis", excess_kurtosis(returns), "dimensionless",
                               "mean((return - mean)^4) / variance^2 - 3", {}, window, source_ms, {}, data_source, data_quality));
    }
    return result;
}

MetricTrace probability_trace(double spot, double threshold, double seconds_remaining,
                              double annual_volatility, double annual_drift,
                              std::int64_t source_timestamp_ms,
                              const std::string& data_source,
                              const std::string& data_quality) {
    const double value = gbm_up_probability(spot, threshold, seconds_remaining,
                                             annual_volatility, annual_drift);
    return trace("GBM UP Probability", 100.0 * value, "%",
                 "Phi((ln(spot/threshold) + (drift - 0.5*vol^2)*T) / (vol*sqrt(T)))",
                 {{"spot", spot}, {"threshold", threshold},
                  {"seconds_remaining", seconds_remaining},
                  {"annual_volatility", annual_volatility}, {"annual_drift", annual_drift}},
                 "to settlement", source_timestamp_ms,
                 "GBM baseline; threshold is treated as an exact terminal observation",
                 data_source, data_quality);
}

MetricTrace expected_value_trace(double win_probability, double executable_price,
                                 double fee_per_share, double slippage_per_share,
                                 std::int64_t source_timestamp_ms,
                                 const std::string& data_source,
                                 const std::string& data_quality) {
    return trace("Net Expected Value", expected_value(win_probability, executable_price,
                                                       fee_per_share, slippage_per_share),
                 "USDC/share", "win_probability - executable_price - fee - slippage",
                 {{"win_probability", win_probability}, {"executable_price", executable_price},
                  {"fee_per_share", fee_per_share}, {"slippage_per_share", slippage_per_share}},
                 "one share held to settlement", source_timestamp_ms,
                 "winning share pays 1 USDC; losing share pays 0 USDC",
                 data_source, data_quality);
}

}  // namespace btcq
