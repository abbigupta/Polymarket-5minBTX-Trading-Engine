#include "btcq/math_engine.hpp"
#include "btcq/orderbook.hpp"
#include "btcq/probability.hpp"
#include "btcq/risk.hpp"

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;

PYBIND11_MODULE(btc_quant_core, module) {
    module.doc() = "C++ quantitative calculations for the BTC terminal";

    py::class_<btcq::Sample>(module, "Sample")
        .def(py::init<double, double>(), py::arg("price"), py::arg("timestamp_seconds"))
        .def_readwrite("price", &btcq::Sample::price)
        .def_readwrite("timestamp_seconds", &btcq::Sample::timestamp_seconds);

    py::class_<btcq::VelocityProjection>(module, "VelocityProjection")
        .def_readonly("window_seconds", &btcq::VelocityProjection::window_seconds)
        .def_readonly("window_start_timestamp_seconds", &btcq::VelocityProjection::window_start_timestamp_seconds)
        .def_readonly("window_start_price", &btcq::VelocityProjection::window_start_price)
        .def_readonly("current_price", &btcq::VelocityProjection::current_price)
        .def_readonly("current_timestamp_seconds", &btcq::VelocityProjection::current_timestamp_seconds)
        .def_readonly("average_velocity", &btcq::VelocityProjection::average_velocity)
        .def_readonly("threshold", &btcq::VelocityProjection::threshold)
        .def_readonly("seconds_remaining", &btcq::VelocityProjection::seconds_remaining)
        .def_readonly("projected_price", &btcq::VelocityProjection::projected_price)
        .def_readonly("seconds_to_cross", &btcq::VelocityProjection::seconds_to_cross)
        .def_readonly("crosses_before_expiry", &btcq::VelocityProjection::crosses_before_expiry);

    py::class_<btcq::MetricTrace>(module, "MetricTrace")
        .def_readonly("name", &btcq::MetricTrace::name)
        .def_readonly("value", &btcq::MetricTrace::value)
        .def_readonly("units", &btcq::MetricTrace::units)
        .def_readonly("formula", &btcq::MetricTrace::formula)
        .def_readonly("inputs", &btcq::MetricTrace::inputs)
        .def_readonly("lookback", &btcq::MetricTrace::lookback)
        .def_readonly("source_timestamp_ms", &btcq::MetricTrace::source_timestamp_ms)
        .def_readonly("calculation_timestamp_ms", &btcq::MetricTrace::calculation_timestamp_ms)
        .def_readonly("data_source", &btcq::MetricTrace::data_source)
        .def_readonly("assumptions", &btcq::MetricTrace::assumptions)
        .def_readonly("data_quality", &btcq::MetricTrace::data_quality)
        .def_readonly("precision", &btcq::MetricTrace::precision);

    py::class_<btcq::MonteCarloResult>(module, "MonteCarloResult")
        .def_readonly("probability_up", &btcq::MonteCarloResult::probability_up)
        .def_readonly("probability_down", &btcq::MonteCarloResult::probability_down)
        .def_readonly("expected_terminal_price", &btcq::MonteCarloResult::expected_terminal_price)
        .def_readonly("quantile_05", &btcq::MonteCarloResult::quantile_05)
        .def_readonly("quantile_50", &btcq::MonteCarloResult::quantile_50)
        .def_readonly("quantile_95", &btcq::MonteCarloResult::quantile_95)
        .def_readonly("sampling_standard_error", &btcq::MonteCarloResult::sampling_standard_error)
        .def_readonly("confidence_low", &btcq::MonteCarloResult::confidence_low)
        .def_readonly("confidence_high", &btcq::MonteCarloResult::confidence_high)
        .def_readonly("paths", &btcq::MonteCarloResult::paths)
        .def_readonly("steps", &btcq::MonteCarloResult::steps)
        .def_readonly("seed", &btcq::MonteCarloResult::seed);

    py::class_<btcq::ProbabilityGreeks>(module, "ProbabilityGreeks")
        .def_readonly("delta", &btcq::ProbabilityGreeks::delta)
        .def_readonly("gamma", &btcq::ProbabilityGreeks::gamma)
        .def_readonly("vega", &btcq::ProbabilityGreeks::vega)
        .def_readonly("remaining_time_sensitivity", &btcq::ProbabilityGreeks::remaining_time_sensitivity);

    py::class_<btcq::Level>(module, "Level")
        .def(py::init<double, double>(), py::arg("price"), py::arg("size"))
        .def_readwrite("price", &btcq::Level::price)
        .def_readwrite("size", &btcq::Level::size);

    py::class_<btcq::ExecutionEstimate>(module, "ExecutionEstimate")
        .def_readonly("requested_size", &btcq::ExecutionEstimate::requested_size)
        .def_readonly("filled_size", &btcq::ExecutionEstimate::filled_size)
        .def_readonly("average_price", &btcq::ExecutionEstimate::average_price)
        .def_readonly("slippage", &btcq::ExecutionEstimate::slippage)
        .def_readonly("complete", &btcq::ExecutionEstimate::complete);

    py::class_<btcq::OrderBookSnapshot>(module, "OrderBookSnapshot")
        .def_readonly("bids", &btcq::OrderBookSnapshot::bids)
        .def_readonly("asks", &btcq::OrderBookSnapshot::asks)
        .def_readonly("best_bid", &btcq::OrderBookSnapshot::best_bid)
        .def_readonly("best_ask", &btcq::OrderBookSnapshot::best_ask)
        .def_readonly("midpoint", &btcq::OrderBookSnapshot::midpoint)
        .def_readonly("spread", &btcq::OrderBookSnapshot::spread)
        .def_readonly("relative_spread", &btcq::OrderBookSnapshot::relative_spread)
        .def_readonly("bid_depth", &btcq::OrderBookSnapshot::bid_depth)
        .def_readonly("ask_depth", &btcq::OrderBookSnapshot::ask_depth)
        .def_readonly("imbalance", &btcq::OrderBookSnapshot::imbalance)
        .def_readonly("microprice", &btcq::OrderBookSnapshot::microprice)
        .def_readonly("trade_flow_imbalance", &btcq::OrderBookSnapshot::trade_flow_imbalance)
        .def_readonly("timestamp_ms", &btcq::OrderBookSnapshot::timestamp_ms);

    py::class_<btcq::OrderBook>(module, "OrderBook")
        .def(py::init<>())
        .def("set_snapshot", &btcq::OrderBook::set_snapshot)
        .def("apply_update", &btcq::OrderBook::apply_update)
        .def("record_trade", &btcq::OrderBook::record_trade)
        .def("snapshot", &btcq::OrderBook::snapshot, py::arg("depth") = 10)
        .def("estimate_execution", &btcq::OrderBook::estimate_execution,
             py::arg("buy"), py::arg("size"))
        .def("clear", &btcq::OrderBook::clear);

    py::class_<btcq::TradeAnalytics>(module, "TradeAnalytics")
        .def_readonly("probability", &btcq::TradeAnalytics::probability)
        .def_readonly("price", &btcq::TradeAnalytics::price)
        .def_readonly("quantity", &btcq::TradeAnalytics::quantity)
        .def_readonly("fee_per_share", &btcq::TradeAnalytics::fee_per_share)
        .def_readonly("slippage_per_share", &btcq::TradeAnalytics::slippage_per_share)
        .def_readonly("gross_ev_per_share", &btcq::TradeAnalytics::gross_ev_per_share)
        .def_readonly("net_ev_per_share", &btcq::TradeAnalytics::net_ev_per_share)
        .def_readonly("break_even_probability", &btcq::TradeAnalytics::break_even_probability)
        .def_readonly("max_profit", &btcq::TradeAnalytics::max_profit)
        .def_readonly("max_loss", &btcq::TradeAnalytics::max_loss)
        .def_readonly("expected_profit", &btcq::TradeAnalytics::expected_profit)
        .def_readonly("expected_roi", &btcq::TradeAnalytics::expected_roi)
        .def_readonly("full_kelly", &btcq::TradeAnalytics::full_kelly)
        .def_readonly("selected_kelly", &btcq::TradeAnalytics::selected_kelly)
        .def_readonly("suggested_quantity", &btcq::TradeAnalytics::suggested_quantity);

    py::class_<btcq::BudgetScenario>(module, "BudgetScenario")
        .def_readonly("budget", &btcq::BudgetScenario::budget)
        .def_readonly("deployed", &btcq::BudgetScenario::deployed)
        .def_readonly("unspent", &btcq::BudgetScenario::unspent)
        .def_readonly("shares", &btcq::BudgetScenario::shares)
        .def_readonly("average_price", &btcq::BudgetScenario::average_price)
        .def_readonly("worst_price", &btcq::BudgetScenario::worst_price)
        .def_readonly("fees", &btcq::BudgetScenario::fees)
        .def_readonly("payout_if_win", &btcq::BudgetScenario::payout_if_win)
        .def_readonly("profit_if_win", &btcq::BudgetScenario::profit_if_win)
        .def_readonly("loss_if_lose", &btcq::BudgetScenario::loss_if_lose)
        .def_readonly("expected_profit", &btcq::BudgetScenario::expected_profit)
        .def_readonly("expected_roi", &btcq::BudgetScenario::expected_roi)
        .def_readonly("full_budget_executable", &btcq::BudgetScenario::full_budget_executable);

    py::class_<btcq::ExitScenario>(module, "ExitScenario")
        .def_readonly("requested_shares", &btcq::ExitScenario::requested_shares)
        .def_readonly("filled_shares", &btcq::ExitScenario::filled_shares)
        .def_readonly("gross_proceeds", &btcq::ExitScenario::gross_proceeds)
        .def_readonly("fees", &btcq::ExitScenario::fees)
        .def_readonly("net_proceeds", &btcq::ExitScenario::net_proceeds)
        .def_readonly("cost_basis_for_filled", &btcq::ExitScenario::cost_basis_for_filled)
        .def_readonly("profit", &btcq::ExitScenario::profit)
        .def_readonly("return_fraction", &btcq::ExitScenario::return_fraction)
        .def_readonly("complete", &btcq::ExitScenario::complete);

    module.def("log_return", &btcq::log_return);
    module.def("rolling_mean", &btcq::rolling_mean);
    module.def("rolling_median", &btcq::rolling_median);
    module.def("exponential_moving_average", &btcq::exponential_moving_average);
    module.def("weighted_moving_average", &btcq::weighted_moving_average);
    module.def("sample_standard_deviation", &btcq::sample_standard_deviation);
    module.def("return_skewness", &btcq::return_skewness);
    module.def("excess_kurtosis", &btcq::excess_kurtosis);
    module.def("autocorrelation", &btcq::autocorrelation, py::arg("values"), py::arg("lag") = 1);
    module.def("moving_average_slope", &btcq::moving_average_slope);
    module.def("ewma_annualized_volatility", &btcq::ewma_annualized_volatility,
               py::arg("samples"), py::arg("decay") = 0.94);
    module.def("parkinson_annualized_volatility", &btcq::parkinson_annualized_volatility);
    module.def("velocity", &btcq::velocity);
    module.def("project_velocity_crossing", &btcq::project_velocity_crossing,
               py::arg("samples"), py::arg("threshold"), py::arg("seconds_remaining"),
               py::arg("window_seconds") = 3.0);
    module.def("acceleration", &btcq::acceleration);
    module.def("annualized_realized_volatility", &btcq::annualized_realized_volatility);
    module.def("gbm_up_probability", &btcq::gbm_up_probability,
               py::arg("spot"), py::arg("threshold"), py::arg("seconds_remaining"),
               py::arg("annual_volatility"), py::arg("annual_drift") = 0.0);
    module.def("expected_value", &btcq::expected_value);
    module.def("kelly_cost_fraction", &btcq::kelly_cost_fraction);
    module.def("analyze", &btcq::analyze,
               py::arg("samples"), py::arg("data_source") = "price stream",
               py::arg("data_quality") = "observed",
               py::call_guard<py::gil_scoped_release>());
    module.def("probability_trace", &btcq::probability_trace,
               py::arg("spot"), py::arg("threshold"), py::arg("seconds_remaining"),
               py::arg("annual_volatility"), py::arg("annual_drift"),
               py::arg("source_timestamp_ms"), py::arg("data_source") = "settlement feed",
               py::arg("data_quality") = "observed");
    module.def("expected_value_trace", &btcq::expected_value_trace,
               py::arg("win_probability"), py::arg("executable_price"),
               py::arg("fee_per_share"), py::arg("slippage_per_share"),
               py::arg("source_timestamp_ms"), py::arg("data_source") = "order book",
               py::arg("data_quality") = "observed");
    module.def("monte_carlo_gbm", &btcq::monte_carlo_gbm,
               py::arg("spot"), py::arg("threshold"), py::arg("seconds_remaining"),
               py::arg("annual_volatility"), py::arg("annual_drift") = 0.0,
               py::arg("paths") = 20'000, py::arg("steps") = 60, py::arg("seed") = 7,
               py::call_guard<py::gil_scoped_release>());
    module.def("probability_greeks", &btcq::probability_greeks,
               py::arg("spot"), py::arg("threshold"), py::arg("seconds_remaining"),
               py::arg("annual_volatility"), py::arg("annual_drift") = 0.0);
    module.def("polymarket_fee_per_share", &btcq::polymarket_fee_per_share);
    module.def("analyze_trade", &btcq::analyze_trade);
    module.def("analyze_budget", &btcq::analyze_budget,
               py::arg("budget"), py::arg("probability"), py::arg("asks"), py::arg("fee_rate"));
    module.def("analyze_exit", &btcq::analyze_exit,
               py::arg("quantity"), py::arg("remaining_cost_basis"), py::arg("bids"),
               py::arg("fee_rate"), py::arg("us_fee_rounding") = false);
}
