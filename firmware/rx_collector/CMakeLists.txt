cmake_minimum_required(VERSION 3.16)

# example_connect(): Wi-Fi connection from menuconfig (SSID / password)
set(EXTRA_COMPONENT_DIRS $ENV{IDF_PATH}/examples/common_components/protocol_examples_common)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(rx_collector)
