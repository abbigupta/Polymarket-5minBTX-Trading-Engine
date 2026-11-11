cmake_minimum_required(VERSION 3.20)
project(btc_quant_terminal VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

add_library(btc_quant_engine
    engine/src/math_engine.cpp
    engine/src/orderbook.cpp
    engine/src/probability.cpp
    engine/src/risk.cpp
)
target_include_directories(btc_quant_engine PUBLIC engine/include)
target_compile_options(btc_quant_engine PRIVATE
    $<$<CXX_COMPILER_ID:AppleClang,Clang,GNU>:-Wall -Wextra -Wpedantic>
)
set_target_properties(btc_quant_engine PROPERTIES POSITION_INDEPENDENT_CODE ON)

set(PYBIND11_FINDPYTHON ON)
find_package(Python COMPONENTS Interpreter Development.Module REQUIRED)
find_package(pybind11 CONFIG REQUIRED)
pybind11_add_module(btc_quant_core bindings/module.cpp)
target_link_libraries(btc_quant_core PRIVATE btc_quant_engine)
install(TARGETS btc_quant_core LIBRARY DESTINATION .)

include(CTest)
if(BUILD_TESTING)
    add_executable(math_engine_tests engine/tests/math_engine_tests.cpp)
    target_link_libraries(math_engine_tests PRIVATE btc_quant_engine)
    add_test(NAME math_engine_tests COMMAND math_engine_tests)
endif()
