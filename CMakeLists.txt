cmake_minimum_required(VERSION 3.20)
project(harmonica_native LANGUAGES CXX)

if(CMAKE_SOURCE_DIR STREQUAL CMAKE_BINARY_DIR)
    message(FATAL_ERROR "Use a separate build directory: cmake -S . -B build/native")
endif()

find_package(Python 3.9 REQUIRED COMPONENTS Interpreter Development.Module)
execute_process(COMMAND "${Python_EXECUTABLE}" -m pybind11 --cmakedir
                OUTPUT_VARIABLE pybind11_DIR OUTPUT_STRIP_TRAILING_WHITESPACE
                COMMAND_ERROR_IS_FATAL ANY)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_harmonica_native native/meter.cpp native/engine.cpp native/analyze.cpp)
target_compile_features(_harmonica_native PRIVATE cxx_std_20)
set_target_properties(_harmonica_native PROPERTIES CXX_EXTENSIONS OFF)
if(MSVC)
    target_compile_options(_harmonica_native PRIVATE /utf-8 /W4)
endif()
install(TARGETS _harmonica_native LIBRARY DESTINATION audio RUNTIME DESTINATION audio)

enable_testing()
add_test(NAME native_meter COMMAND "${Python_EXECUTABLE}" "${CMAKE_SOURCE_DIR}/test/native_smoke.py"
         "$<TARGET_FILE_DIR:_harmonica_native>")
