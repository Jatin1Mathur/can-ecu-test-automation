// ACC ECU core logic + CAN frame codec - portable C++17, no Arduino or ESP-IDF headers.
//
// Same behaviour as src/acc_ecu/logic.py and the same frame layout as dbc/acc.dbc.
// Because it has no hardware dependencies, it is compiled on the PC as well
// (firmware/host_check) and compared against the Python model in the test suite.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace acc {

enum class State : uint8_t { Off = 0, Standby = 1, Active = 2, Fault = 4 };
enum class Fault : uint8_t { None = 0, SpeedTimeout = 1, RadarTimeout = 2 };

// ---- calibration (keep in sync with logic.py) ----------------------------------
constexpr float kMinEngageSpeedKph = 30.0f;
constexpr int kSetSpeedMin = 30;
constexpr int kSetSpeedMax = 180;
constexpr float kAccelMin = -3.5f;
constexpr float kAccelMax = 2.0f;
constexpr uint32_t kSpeedTimeoutMs = 100;
constexpr uint32_t kRadarTimeoutMs = 250;
constexpr uint32_t kRecoveryMs = 200;
constexpr float kTimeGaps[4] = {1.0f, 1.5f, 2.0f, 2.5f};
constexpr float kMinGapM = 5.0f;
constexpr float kKSpeed = 0.4f;
constexpr float kKGap = 0.25f;
constexpr float kKRelSpeed = 0.6f;

// ---- CAN IDs ----------------------------------------------------------------------
constexpr uint32_t kIdVehicleData = 0x100;
constexpr uint32_t kIdDriverInput = 0x110;
constexpr uint32_t kIdRadarObject = 0x120;
constexpr uint32_t kIdAccStatus = 0x200;

struct Inputs {
    float vehicle_speed_kph = 0;
    bool main_switch = false, set_request = false, cancel = false, brake = false;
    uint8_t time_gap_level = 1;
    int set_speed_kph = 0;
    bool object_valid = false;
    float object_distance_m = 0, object_rel_speed_mps = 0;
    bool have_vehicle = false, have_driver = false, have_radar = false;
    uint32_t t_vehicle_ms = 0, t_driver_ms = 0, t_radar_ms = 0;
};

struct Outputs {
    State state = State::Off;
    Fault fault = Fault::None;
    int set_speed_display_kph = 0;
    float target_accel = 0;
};

// ---- Intel (little-endian) bit access, as in the DBC "@1" signals ----------------
inline uint32_t get_bits(const uint8_t* d, unsigned start, unsigned len) {
    uint64_t raw = 0;
    for (int i = 7; i >= 0; --i) raw = (raw << 8) | d[i];
    return static_cast<uint32_t>((raw >> start) & ((1ull << len) - 1));
}
inline void set_bits(uint8_t* d, unsigned start, unsigned len, uint32_t value) {
    uint64_t raw = 0;
    for (int i = 7; i >= 0; --i) raw = (raw << 8) | d[i];
    const uint64_t mask = ((1ull << len) - 1) << start;
    raw = (raw & ~mask) | ((static_cast<uint64_t>(value) << start) & mask);
    for (int i = 0; i < 8; ++i) d[i] = static_cast<uint8_t>(raw >> (8 * i));
}
inline int32_t sign_extend(uint32_t v, unsigned len) {
    const uint32_t m = 1u << (len - 1);
    return static_cast<int32_t>((v ^ m) - m);
}

// ---- decoders: update Inputs from a received frame ---------------------------------
inline bool decode(uint32_t id, const uint8_t* d, uint32_t now_ms, Inputs& in) {
    switch (id) {
        case kIdVehicleData:
            in.vehicle_speed_kph = get_bits(d, 0, 16) * 0.01f;
            in.have_vehicle = true;
            in.t_vehicle_ms = now_ms;
            return true;
        case kIdDriverInput:
            in.main_switch = get_bits(d, 0, 1);
            in.set_request = get_bits(d, 1, 1);
            in.cancel = get_bits(d, 2, 1);
            in.brake = get_bits(d, 3, 1);
            in.time_gap_level = static_cast<uint8_t>(get_bits(d, 4, 2));
            in.set_speed_kph = static_cast<int>(get_bits(d, 8, 8));
            in.have_driver = true;
            in.t_driver_ms = now_ms;
            return true;
        case kIdRadarObject:
            in.object_valid = get_bits(d, 0, 1);
            in.object_distance_m = get_bits(d, 8, 12) * 0.1f;
            in.object_rel_speed_mps = sign_extend(get_bits(d, 20, 12), 12) * 0.1f;
            in.have_radar = true;
            in.t_radar_ms = now_ms;
            return true;
        default:
            return false;
    }
}

inline void encode_status(const Outputs& out, uint8_t counter, uint8_t* d) {
    std::fill(d, d + 8, 0);
    set_bits(d, 0, 3, static_cast<uint32_t>(out.state));
    set_bits(d, 3, 4, static_cast<uint32_t>(out.fault));
    set_bits(d, 8, 8, static_cast<uint32_t>(out.set_speed_display_kph));
    const long raw = std::lround(out.target_accel / 0.01f);
    set_bits(d, 16, 12, static_cast<uint32_t>(raw) & 0xFFF);
    set_bits(d, 28, 4, counter & 0xF);
}

// ---- controller (one call per 20 ms task cycle) --------------------------------------
class Controller {
public:
    Outputs step(const Inputs& in, uint32_t now_ms) {
        if (!started_) { started_ = true; t_start_ms_ = now_ms; }
        const bool rising_edge = in.set_request && !prev_set_request_;
        prev_set_request_ = in.set_request;

        if (!in.main_switch) {
            state_ = State::Off; fault_ = Fault::None; ok_since_valid_ = false;
        } else {
            const Fault f = check_inputs(in, now_ms);
            if (f != Fault::None) {
                state_ = State::Fault; fault_ = f; ok_since_valid_ = false;
            } else if (state_ == State::Fault) {
                if (!ok_since_valid_) { ok_since_valid_ = true; ok_since_ms_ = now_ms; }
                if (now_ms - ok_since_ms_ >= kRecoveryMs) { state_ = State::Standby; fault_ = Fault::None; }
            } else if (state_ == State::Off) {
                if (in.have_vehicle && in.have_radar) state_ = State::Standby;
            } else if (state_ == State::Standby) {
                if (rising_edge && !in.brake && in.vehicle_speed_kph >= kMinEngageSpeedKph) {
                    const int requested = in.set_speed_kph ? in.set_speed_kph
                                                           : static_cast<int>(std::lround(in.vehicle_speed_kph));
                    set_speed_kph_ = limit_set_speed(requested);
                    state_ = State::Active;
                }
            } else if (state_ == State::Active) {
                if (in.brake || in.cancel) state_ = State::Standby;
                else if (in.set_speed_kph) set_speed_kph_ = limit_set_speed(in.set_speed_kph);
            }
        }

        Outputs out;
        out.state = state_;
        out.fault = fault_;
        out.set_speed_display_kph = state_ == State::Active ? set_speed_kph_ : 0;
        out.target_accel = state_ == State::Active ? control(in) : 0.0f;
        return out;
    }

private:
    bool timed_out(bool have, uint32_t t_last, uint32_t now, uint32_t limit) const {
        const uint32_t ref = have ? t_last : t_start_ms_;
        return (now - ref) > limit;  // unsigned subtraction is safe across millis() wrap-around
    }
    Fault check_inputs(const Inputs& in, uint32_t now) const {
        if (timed_out(in.have_vehicle, in.t_vehicle_ms, now, kSpeedTimeoutMs)) return Fault::SpeedTimeout;
        if (timed_out(in.have_radar, in.t_radar_ms, now, kRadarTimeoutMs)) return Fault::RadarTimeout;
        return Fault::None;
    }
    static int limit_set_speed(int kph) { return std::clamp(kph, kSetSpeedMin, kSetSpeedMax); }
    float control(const Inputs& in) const {
        const float v = in.vehicle_speed_kph / 3.6f;
        const float v_set = set_speed_kph_ / 3.6f;
        float a = kKSpeed * (v_set - v);
        if (in.object_valid) {
            const float gap = std::max(kMinGapM, v * kTimeGaps[in.time_gap_level & 3]);
            const float a_gap = kKGap * (in.object_distance_m - gap) + kKRelSpeed * in.object_rel_speed_mps;
            a = std::min(a, a_gap);
        }
        a = std::clamp(a, kAccelMin, kAccelMax);
        return std::round(a * 100.0f) / 100.0f;
    }

    State state_ = State::Off;
    Fault fault_ = Fault::None;
    int set_speed_kph_ = 0;
    bool prev_set_request_ = false;
    bool started_ = false;
    uint32_t t_start_ms_ = 0;
    bool ok_since_valid_ = false;
    uint32_t ok_since_ms_ = 0;
};

}  // namespace acc
