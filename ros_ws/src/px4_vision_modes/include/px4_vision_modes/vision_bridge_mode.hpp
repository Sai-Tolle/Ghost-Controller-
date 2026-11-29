#pragma once

#include <chrono>
#include <cmath>
#include <memory>
#include <mutex>
#include <optional>
#include <string>

#include <Eigen/Core>
#include <px4_msgs/msg/trajectory_setpoint.hpp>
#include <px4_ros2/components/mode.hpp>
#include <px4_ros2/control/setpoint_types/experimental/trajectory.hpp>
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/bool.hpp>

namespace px4_vision_modes
{

/**
 * @brief Native PX4 ROS 2 external flight mode bridging a Python vision node
 *        (Person Track or Depth Explore) into PX4 via px4_ros2::TrajectorySetpointType.
 */
class VisionBridgeMode : public px4_ros2::ModeBase
{
public:
  VisionBridgeMode(
    rclcpp::Node & node,
    const std::string & mode_name,
    const std::string & vision_prefix)
  : px4_ros2::ModeBase(
      node,
      px4_ros2::ModeBase::Settings{mode_name, /*want_activate_even_while_disarmed=*/true}),
    _mode_name(mode_name),
    _vision_prefix(vision_prefix)
  {
    _trajectory_sp = std::make_shared<px4_ros2::TrajectorySetpointType>(*this);
    setSetpointUpdateRate(20.0f);

    const auto latched_qos = rclcpp::QoS(1).reliable().transient_local();
    _enable_pub = node.create_publisher<std_msgs::msg::Bool>(
      _vision_prefix + "/enable", latched_qos);

    _cmd_sp_sub = node.create_subscription<px4_msgs::msg::TrajectorySetpoint>(
      _vision_prefix + "/cmd_sp",
      rclcpp::QoS(10).best_effort(),
      [this](const px4_msgs::msg::TrajectorySetpoint::SharedPtr msg) {
        std::lock_guard<std::mutex> lock(_sp_mutex);
        _latest_sp = *msg;
        _last_sp_rx = std::chrono::steady_clock::now();
        _has_sp = true;
      });

    publishEnable(false);
  }

  ~VisionBridgeMode() override
  {
    publishEnable(false);
  }

  void onActivate() override
  {
    {
      std::lock_guard<std::mutex> lock(_sp_mutex);
      _has_sp = false;
    }
    publishEnable(true);
    RCLCPP_INFO(
      node().get_logger(),
      "[%s] PX4 external mode activated (mode_id=%u, armed=%s)",
      _mode_name.c_str(), static_cast<unsigned>(id()), isArmed() ? "true" : "false");
  }

  void onDeactivate() override
  {
    publishEnable(false);
    RCLCPP_INFO(
      node().get_logger(),
      "[%s] PX4 external mode deactivated (mode_id=%u)",
      _mode_name.c_str(), static_cast<unsigned>(id()));
  }

  void updateSetpoint(float /*dt_s*/) override
  {
    px4_msgs::msg::TrajectorySetpoint sp{};
    bool valid = false;
    {
      std::lock_guard<std::mutex> lock(_sp_mutex);
      if (_has_sp) {
        const auto age = std::chrono::steady_clock::now() - _last_sp_rx;
        if (age <= std::chrono::milliseconds(600)) {
          sp = _latest_sp;
          valid = true;
        }
      }
    }

    if (!isArmed() || !valid) {
      // Stream a safe hover setpoint when disarmed or awaiting vision inference
      _trajectory_sp->update(
        Eigen::Vector3f(0.0f, 0.0f, 0.0f),
        std::nullopt,
        std::nullopt,
        0.0f);
      return;
    }

    const float vx = std::isfinite(sp.velocity[0]) ? sp.velocity[0] : 0.0f;
    const float vy = std::isfinite(sp.velocity[1]) ? sp.velocity[1] : 0.0f;
    const float vz = std::isfinite(sp.velocity[2]) ? sp.velocity[2] : 0.0f;

    std::optional<float> yaw = std::nullopt;
    if (std::isfinite(sp.yaw)) {
      yaw = sp.yaw;
    }
    std::optional<float> yawspeed = 0.0f;
    if (std::isfinite(sp.yawspeed)) {
      yawspeed = sp.yawspeed;
    }

    _trajectory_sp->update(
      Eigen::Vector3f(vx, vy, vz),
      std::nullopt,
      yaw,
      yawspeed);
  }

private:
  void publishEnable(bool enabled)
  {
    std_msgs::msg::Bool msg{};
    msg.data = enabled;
    _enable_pub->publish(msg);
  }

  std::string _mode_name;
  std::string _vision_prefix;
  std::shared_ptr<px4_ros2::TrajectorySetpointType> _trajectory_sp;
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr _enable_pub;
  rclcpp::Subscription<px4_msgs::msg::TrajectorySetpoint>::SharedPtr _cmd_sp_sub;

  std::mutex _sp_mutex;
  px4_msgs::msg::TrajectorySetpoint _latest_sp{};
  std::chrono::steady_clock::time_point _last_sp_rx{};
  bool _has_sp{false};
};

class PersonTrackModeNode : public rclcpp::Node
{
public:
  PersonTrackModeNode()
  : rclcpp::Node("px4_person_track_mode")
  {
    _mode = std::make_unique<VisionBridgeMode>(*this, "Person Track", "/vision/person_track");
    if (!_mode->doRegister()) {
      throw std::runtime_error("Failed to register PX4 external mode: Person Track");
    }
  }

private:
  std::unique_ptr<VisionBridgeMode> _mode;
};

class DepthExploreModeNode : public rclcpp::Node
{
public:
  DepthExploreModeNode()
  : rclcpp::Node("px4_depth_explore_mode")
  {
    _mode = std::make_unique<VisionBridgeMode>(*this, "Depth Explore", "/vision/depth");
    if (!_mode->doRegister()) {
      throw std::runtime_error("Failed to register PX4 external mode: Depth Explore");
    }
  }

private:
  std::unique_ptr<VisionBridgeMode> _mode;
};

} // namespace px4_vision_modes
