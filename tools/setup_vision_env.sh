#!/usr/bin/env bash
# Ghost Controller — self-contained Linux Vision / Offboard runtime provisioner.
#
# Installs an isolated ROS 2 Humble environment (via micromamba + robostack-humble)
# into ~/.local/share/GhostHandler/vision-env, auto-detects NVIDIA GPU vs CPU for
# ONNX Runtime (onnxruntime-gpu vs onnxruntime), builds MicroXRCEAgent if missing,
# and compiles ros_ws (px4_msgs, px4_ros2_cpp, px4_vision_modes, px4_vision_offboard)
# into ~/.local/share/GhostHandler/ros_ws.
#
# Works on Ubuntu 20.04/22.04/24.04+, Debian, Fedora, Arch (x86_64 and aarch64)
# without touching system Python or requiring apt ROS 2 repositories.
set -euo pipefail
umask 022

if [ "$(id -u)" -eq 0 ]; then
    echo "Run setup_vision_env.sh as your normal user (not root)." >&2
    exit 1
fi

REPO_URL="${GH_REPO_URL:-https://github.com/Sai-Tolle/Ghost-Controller-.git}"
REPO_BRANCH="${GH_REPO_BRANCH:-main}"
PREFIX="${GH_VISION_PREFIX:-$HOME/.local/share/GhostHandler}"
SRC_DIR=""
WITH_SIM=0
GPU_MODE="auto"
SKIP_AGENT=0

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)      PREFIX="$2"; shift 2 ;;
        --src-dir)     SRC_DIR="$2"; shift 2 ;;
        --with-sim)    WITH_SIM=1; shift ;;
        --gpu)         GPU_MODE="$2"; shift 2 ;;
        --skip-agent)  SKIP_AGENT=1; shift ;;
        -h|--help)
            cat <<EOF
Usage: $0 [--prefix DIR] [--src-dir ROS_WS_DIR] [--with-sim] [--gpu auto|cuda|cpu|openvino] [--skip-agent]
EOF
            exit 0 ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1 ;;
    esac
done

ARCH=$(uname -m)
case "$ARCH" in
    x86_64)  MAMBA_ARCH="linux-64" ;;
    aarch64) MAMBA_ARCH="linux-aarch64" ;;
    *)
        echo "Unsupported Linux architecture: $ARCH (need x86_64 or aarch64)" >&2
        exit 1 ;;
esac

say() { printf '\n>> [vision-setup] %s\n' "$*"; }
fetch() { curl -fsSL --proto '=https' --tlsv1.2 "$@"; }

BIN_DIR="$PREFIX/bin"
ENV_DIR="$PREFIX/vision-env"
WS_DST="$PREFIX/ros_ws"
MAMBA="$BIN_DIR/micromamba"
export MAMBA_ROOT_PREFIX="$PREFIX/mamba"

mkdir -p "$BIN_DIR" "$MAMBA_ROOT_PREFIX" "$WS_DST"

# 1. Resolve ros_ws source + models directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
if [ -z "$SRC_DIR" ]; then
    if [ -d "$REPO_ROOT/ros_ws/src" ]; then
        SRC_DIR="$REPO_ROOT/ros_ws"
    fi
fi

TMP_WORK=$(mktemp -d)
trap 'rm -rf "$TMP_WORK"' EXIT

if [ -z "$SRC_DIR" ] || [ ! -d "$SRC_DIR/src" ]; then
    say "Fetching ros_ws sources and ONNX models from $REPO_URL ($REPO_BRANCH)..."
    git clone --depth 1 --filter=blob:none --sparse --branch "$REPO_BRANCH" "$REPO_URL" "$TMP_WORK/repo"
    git -C "$TMP_WORK/repo" sparse-checkout set ros_ws/src ros_ws/models
    SRC_DIR="$TMP_WORK/repo/ros_ws"
fi

# 2. Install micromamba static binary if absent
if [ ! -x "$MAMBA" ]; then
    say "Installing micromamba ($MAMBA_ARCH) into $BIN_DIR..."
    fetch "https://micro.mamba.pm/api/micromamba/${MAMBA_ARCH}/latest" \
        | tar -xj -C "$TMP_WORK" bin/micromamba
    install -m 755 "$TMP_WORK/bin/micromamba" "$MAMBA"
fi

# 3. Create or update isolated Python 3.11 + ROS 2 Humble environment
ROS_PKGS=(
    "python=3.11"
    "pip"
    "ros-humble-ros-base"
    "ros-humble-eigen3-cmake-module"
    "eigen"
    "colcon-common-extensions"
    "cmake"
    "make"
    "ninja"
    "compilers"
    "pkg-config"
    "git"
    "spdlog"
    "fmt"
    "asio"
    "openssl"
)

if [ ! -d "$ENV_DIR/conda-meta" ]; then
    say "Creating isolated ROS 2 Humble environment at $ENV_DIR..."
    "$MAMBA" create -y -p "$ENV_DIR" \
        --override-channels -c robostack-humble -c conda-forge \
        "${ROS_PKGS[@]}"
else
    say "Updating existing ROS 2 Humble environment at $ENV_DIR..."
    "$MAMBA" install -y -p "$ENV_DIR" \
        --override-channels -c robostack-humble -c conda-forge \
        "${ROS_PKGS[@]}"
fi

ENV_PY="$ENV_DIR/bin/python"
ENV_PIP="$ENV_DIR/bin/pip"

# 4. Detect GPU / accelerator and install AI + video Python packages
detect_gpu_mode() {
    if [ "$GPU_MODE" != "auto" ]; then
        echo "$GPU_MODE"
        return
    fi
    if [ -f /etc/nv_tegra_release ]; then
        echo "jetson"
        return
    fi
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        echo "cuda"
        return
    fi
    echo "cpu"
}

ACCEL=$(detect_gpu_mode)
say "Selected ONNX Runtime target: $ACCEL"

# Pin numpy<2 when robostack-humble rclpy/rosidl C extensions require numpy 1.x ABI,
# or detect what numpy version is already present in vision-env.
NP_PIN=$("$ENV_PY" -c "
try:
    import numpy as np
    print('numpy<2' if int(np.__version__.split('.')[0]) < 2 else 'numpy>=2,<2.3')
except ImportError:
    print('numpy<2')
")

ORT_PKG="onnxruntime"
EXTRA_PKGS=()
case "$ACCEL" in
    cuda)
        ORT_PKG="onnxruntime-gpu"
        CUDA_VER=$(nvidia-smi 2>/dev/null | sed -n 's/.*CUDA Version: \([0-9][0-9]*\)\..*/\1/p' | head -n1 || true)
        say "NVIDIA GPU detected (driver CUDA=${CUDA_VER:-unknown}); installing onnxruntime-gpu..."
        ;;
    openvino)
        ORT_PKG="onnxruntime-openvino"
        ;;
    jetson)
        say "NVIDIA Jetson detected; installing base onnxruntime (override with JetPack wheel if CUDA EP needed)..."
        ORT_PKG="onnxruntime"
        ;;
    cpu|*)
        ORT_PKG="onnxruntime"
        ;;
esac

"$ENV_PIP" install --upgrade pip
"$ENV_PIP" install --prefer-binary "$NP_PIN" "empy==3.3.4" "opencv-python-headless<4.12" "av==14.2.0" "$ORT_PKG" "${EXTRA_PKGS[@]}"

if [ "$ACCEL" = "cuda" ]; then
    # Verify CUDAExecutionProvider can actually load (install CUDA/cuDNN pip libs if host lacks them)
    HAS_CUDA_EP=$("$ENV_PY" -c "import onnxruntime as ort; print('1' if 'CUDAExecutionProvider' in ort.get_available_providers() else '0')" || echo "0")
    if [ "$HAS_CUDA_EP" != "1" ]; then
        say "WARNING: CUDAExecutionProvider unavailable; falling back cleanly to CPU onnxruntime." >&2
        "$ENV_PIP" install --force-reinstall "onnxruntime"
    fi
fi

if [ "$WITH_SIM" -eq 1 ]; then
    say "Installing lightweight MuJoCo + pymavlink simulation packages..."
    "$ENV_PIP" install "mujoco>=3.1,<4" "pymavlink~=2.4"
fi

say "Verifying ONNX Runtime providers:"
"$ENV_PY" -c "import onnxruntime as ort, cv2, av, numpy; print('  providers:', ort.get_available_providers()); print('  numpy:', numpy.__version__, 'cv2:', cv2.__version__, 'av:', av.__version__)"

# 5. Sync ros_ws sources & models and compile with colcon inside vision-env
say "Syncing ros_ws sources and ONNX models into $WS_DST..."
rm -rf "$WS_DST/src"
cp -a "$SRC_DIR/src" "$WS_DST/src"
# Strip -Werror in copied px4_ros2_cpp so newer conda-forge GCC warnings don't abort the build
if [ -f "$WS_DST/src/px4-ros2-interface-lib/px4_ros2_cpp/CMakeLists.txt" ]; then
    sed -i 's/ -Werror / /g' "$WS_DST/src/px4-ros2-interface-lib/px4_ros2_cpp/CMakeLists.txt"
fi
if [ -d "$SRC_DIR/models" ]; then
    mkdir -p "$WS_DST/models"
    cp -a "$SRC_DIR/models/." "$WS_DST/models/"
fi

# Ensure generic ar/ranlib exist in $ENV_DIR/bin for ExternalProject superbuilds
for tool in ar ranlib nm strip; do
    if [ ! -e "$ENV_DIR/bin/$tool" ]; then
        cand=$(ls "$ENV_DIR/bin/"*-"$tool" 2>/dev/null | head -n1 || true)
        [ -n "$cand" ] && ln -sf "$cand" "$ENV_DIR/bin/$tool"
    fi
done

# Activate micromamba environment cleanly in a subshell
run_in_env() {
    set +u
    eval "$("$MAMBA" shell hook -s bash)"
    micromamba activate "$ENV_DIR"
    set -u
    "$@"
}

say "Building ros_ws (px4_msgs, px4_ros2_cpp, px4_vision_modes, px4_vision_offboard)..."
(
    cd "$WS_DST"
    run_in_env colcon build \
        --event-handlers console_direct+ \
        --packages-up-to px4_vision_modes px4_vision_offboard \
        --cmake-args -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF -DCMAKE_CXX_FLAGS="-Wno-error"
)

# 6. Build MicroXRCEAgent inside vision-env if not already available & runnable
AGENT_DST="$BIN_DIR/MicroXRCEAgent"
if [ "$SKIP_AGENT" -eq 0 ]; then
    if [ -x "$AGENT_DST" ] && "$AGENT_DST" --help >/dev/null 2>&1; then
        say "MicroXRCEAgent already ready at $AGENT_DST"
    elif command -v MicroXRCEAgent >/dev/null 2>&1 && MicroXRCEAgent --help >/dev/null 2>&1; then
        ln -sf "$(command -v MicroXRCEAgent)" "$AGENT_DST"
        say "Linked existing system MicroXRCEAgent -> $AGENT_DST"
    else
        say "Building Micro-XRCE-DDS-Agent v3.0.1 into $PREFIX..."
        git clone --depth 1 --branch v3.0.1 https://github.com/eProsima/Micro-XRCE-DDS-Agent.git "$TMP_WORK/uxrce"
        mkdir -p "$TMP_WORK/wrap"
        CXX_REAL=$(run_in_env bash -c 'command -v "${CXX:-c++}"')
        cat > "$TMP_WORK/wrap/c++" <<EOF
#!/bin/sh
exec "$CXX_REAL" "\$@" -Wno-error
EOF
        chmod +x "$TMP_WORK/wrap/c++"
        run_in_env cmake -S "$TMP_WORK/uxrce" -B "$TMP_WORK/uxrce/build" -G Ninja \
            -DCMAKE_BUILD_TYPE=Release \
            -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
            -DCMAKE_CXX_COMPILER="$TMP_WORK/wrap/c++" \
            -DCMAKE_INSTALL_PREFIX="$ENV_DIR" \
            -DCMAKE_INSTALL_RPATH="$ENV_DIR/lib" \
            -DUAGENT_USE_SYSTEM_LOGGER=OFF \
            -DUAGENT_USE_SYSTEM_FASTDDS=OFF \
            -DUAGENT_USE_SYSTEM_FASTCDR=OFF \
            -DUAGENT_BUILD_USAGE_EXAMPLES=OFF
        run_in_env cmake --build "$TMP_WORK/uxrce/build" -j"$(nproc)"
        run_in_env cmake --install "$TMP_WORK/uxrce/build"
        ln -sf "$ENV_DIR/bin/MicroXRCEAgent" "$AGENT_DST"
        say "Installed MicroXRCEAgent -> $AGENT_DST"
    fi
fi

say "Vision Offboard runtime ready!"
echo "  Env:   $ENV_DIR"
echo "  ROS2:  $WS_DST"
echo "  Agent: $AGENT_DST"
