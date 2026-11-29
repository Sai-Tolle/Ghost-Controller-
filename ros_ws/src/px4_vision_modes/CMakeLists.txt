cmake_minimum_required(VERSION 3.8)
project(px4_vision_modes)

if(NOT CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic -Wno-unused-parameter)
endif()

find_package(ament_cmake REQUIRED)
find_package(eigen3_cmake_module REQUIRED)
find_package(Eigen3 REQUIRED)
find_package(rclcpp REQUIRED)
find_package(px4_ros2_cpp REQUIRED)
find_package(px4_msgs REQUIRED)
find_package(std_msgs REQUIRED)

include_directories(include ${Eigen3_INCLUDE_DIRS})

add_executable(vision_modes_node src/main.cpp)
ament_target_dependencies(vision_modes_node
  rclcpp
  px4_ros2_cpp
  px4_msgs
  std_msgs
)

install(TARGETS vision_modes_node
  DESTINATION lib/${PROJECT_NAME}
)

ament_package()
