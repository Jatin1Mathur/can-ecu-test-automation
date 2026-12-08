// Runs acc_core on the PC: reads a scenario from stdin, prints one ACC_Status frame per line.
// Used by tests/unit/test_firmware_parity.py to prove the C++ firmware logic and codec
// behave exactly like the Python model and the DBC.
//
// Input line:  <now_ms> <frame_id_hex|-> <8 data bytes hex|->
//   a frame line feeds a received frame; "<now_ms> - -" runs one 20 ms control step.
// Output line per control step: 16 hex chars of the encoded ACC_Status frame.

#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>

#include "acc_core.hpp"

int main() {
    acc::Inputs in;
    acc::Controller ctrl;
    uint8_t counter = 0;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream ss(line);
        uint32_t now = 0;
        std::string id_s, data_s;
        if (!(ss >> now >> id_s >> data_s)) continue;
        if (id_s == "-") {
            uint8_t frame[8];
            acc::encode_status(ctrl.step(in, now), counter, frame);
            counter = (counter + 1) & 0xF;
            for (uint8_t b : frame) std::printf("%02x", b);
            std::printf("\n");
        } else {
            uint8_t data[8] = {};
            for (int i = 0; i < 8; ++i) data[i] = static_cast<uint8_t>(std::stoul(data_s.substr(2 * i, 2), nullptr, 16));
            acc::decode(static_cast<uint32_t>(std::stoul(id_s, nullptr, 16)), data, now, in);
        }
    }
    return 0;
}
