#include <atomic>
#include <chrono>
#include <memory>
#include <thread>

#include <px4_msgs/msg/vehicle_status.hpp>
#include <px4_ros2/components/wait_for_fmu.hpp>
#include <px4_ros2/utils/message_version.hpp>
#include <rclcpp/rclcpp.hpp>

#include "px4_vision_modes/vision_bridge_mode.hpp"

using namespace std::chrono_literals;

namespace
{

bool waitUntilFmuAlive(const rclcpp::Logger & logger)
{
  auto probe = std::make_shared<rclcpp::Node>("px4_vision_modes_probe");
  RCLCPP_INFO(logger, "Waiting for PX4 FMU on DDS...");
  while (rclcpp::ok()) {
    if (px4_ros2::waitForFMU(*probe, rclcpp::Duration::from_seconds(2.0))) {
      RCLCPP_INFO(logger, "PX4 FMU online; registering vision flight modes...");
      return true;
    }
  }
  return false;
}

class FmuWatchdogNode : public rclcpp::Node
{
public:
  explicit FmuWatchdogNode(rclcpp::Executor & exec)
  : rclcpp::Node("px4_vision_modes_watchdog"),
    _exec(exec),
    _last_rx(std::chrono::steady_clock::now())
  {
    _sub = create_subscription<px4_msgs::msg::VehicleStatus>(
      "fmu/out/vehicle_status" + px4_ros2::getMessageNameVersion<px4_msgs::msg::VehicleStatus>(),
      rclcpp::QoS(1).best_effort(),
      [this](const px4_msgs::msg::VehicleStatus::UniquePtr msg) {
        const auto now = std::chrono::steady_clock::now();
        // Detect PX4 reboot (FMU monotonic timestamp reset backward > 2s)
        if (_seen && _last_ts_us > 5000000ULL && msg->timestamp + 2000000ULL < _last_ts_us) {
          RCLCPP_WARN(get_logger(), "PX4 FMU timestamp reset detected; re-registering vision modes...");
          _reboot_detected = true;
          _exec.cancel();
        }
        _last_ts_us = msg->timestamp;
        _last_rx = now;
        _seen = true;
      });

    _timer = create_wall_timer(1s, [this]() {
      if (!_seen) {
        return;
      }
      const auto gap = std::chrono::steady_clock::now() - _last_rx;
      if (gap > 5s) {
        RCLCPP_WARN(get_logger(), "PX4 FMU link lost (>5s); waiting to re-register vision modes...");
        _reboot_detected = true;
        _exec.cancel();
      }
    });
  }

  bool rebootDetected() const { return _reboot_detected; }

private:
  rclcpp::Executor & _exec;
  rclcpp::Subscription<px4_msgs::msg::VehicleStatus>::SharedPtr _sub;
  rclcpp::TimerBase::SharedPtr _timer;
  std::chrono::steady_clock::time_point _last_rx;
  uint64_t _last_ts_us{0};
  bool _seen{false};
  std::atomic<bool> _reboot_detected{false};
};

} // namespace

int main(int argc, char * argv[])
{
  rclcpp::init(argc, argv);
  const auto logger = rclcpp::get_logger("px4_vision_modes");

  while (rclcpp::ok()) {
    if (!waitUntilFmuAlive(logger)) {
      break;
    }

    try {
      auto person_node = std::make_shared<px4_vision_modes::PersonTrackModeNode>();
      auto depth_node = std::make_shared<px4_vision_modes::DepthExploreModeNode>();

      rclcpp::executors::SingleThreadedExecutor exec;
      auto watchdog = std::make_shared<FmuWatchdogNode>(exec);
      exec.add_node(person_node);
      exec.add_node(depth_node);
      exec.add_node(watchdog);

      RCLCPP_INFO(
        logger,
        "Registered PX4 external modes: 'Person Track' and 'Depth Explore'. Spinning...");
      exec.spin();

      if (!watchdog->rebootDetected() || !rclcpp::ok()) {
        break;
      }
    } catch (const std::exception & ex) {
      RCLCPP_WARN(
        logger,
        "Mode registration attempt failed (%s); retrying in 2s...", ex.what());
      std::this_thread::sleep_for(2s);
    }
  }

  if (rclcpp::ok()) {
    rclcpp::shutdown();
  }
  return 0;
}
