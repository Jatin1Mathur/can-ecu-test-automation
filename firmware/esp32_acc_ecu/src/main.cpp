// ACC ECU firmware for ESP32 (HiL device under test).
//
// Hardware: ESP32 (e.g. M5Stack Core) + 3.3 V CAN transceiver (SN65HVD230 / TJA1051T-3)
//   ESP32 GPIO26 (TX) -> transceiver TXD,  ESP32 GPIO36 (RX) <- transceiver RXD   (M5Stack Port B)
//   CANH/CANL -> USB-CAN adapter on the test PC (CANable, PCAN-USB, Vector VN1610, ...)
//   120 ohm termination at both ends of the bus. Bitrate 500 kbit/s.
//
// The ESP32's built-in CAN controller is called TWAI (Two-Wire Automotive Interface).
// Two FreeRTOS tasks:
//   rx task      blocks on twai_receive(), decodes frames into the shared Inputs
//   control task runs every 20 ms with vTaskDelayUntil (no drift), sends ACC_Status

// acc_core.hpp first: Arduino.h defines some function-like macros that must not touch <cmath>/<algorithm>.
#include "acc_core.hpp"

#include <Arduino.h>
#include <driver/twai.h>

#ifndef CAN_TX_PIN
#define CAN_TX_PIN GPIO_NUM_26
#endif
#ifndef CAN_RX_PIN
#define CAN_RX_PIN GPIO_NUM_36
#endif

static acc::Inputs g_inputs;
static SemaphoreHandle_t g_inputs_mutex;
static acc::Controller g_controller;

static uint32_t now_ms() { return static_cast<uint32_t>(millis()); }

static void rx_task(void*) {
    twai_message_t msg;
    for (;;) {
        if (twai_receive(&msg, pdMS_TO_TICKS(50)) != ESP_OK) continue;
        if (msg.extd || msg.rtr || msg.data_length_code < 8) continue;
        if (xSemaphoreTake(g_inputs_mutex, pdMS_TO_TICKS(5)) == pdTRUE) {
            acc::decode(msg.identifier, msg.data, now_ms(), g_inputs);
            xSemaphoreGive(g_inputs_mutex);
        }
    }
}

static void control_task(void*) {
    TickType_t last_wake = xTaskGetTickCount();
    uint8_t counter = 0;
    for (;;) {
        acc::Inputs snapshot;
        if (xSemaphoreTake(g_inputs_mutex, pdMS_TO_TICKS(5)) == pdTRUE) {
            snapshot = g_inputs;  // copy under the lock, compute outside it
            xSemaphoreGive(g_inputs_mutex);
        }
        const acc::Outputs out = g_controller.step(snapshot, now_ms());

        twai_message_t tx = {};
        tx.identifier = acc::kIdAccStatus;
        tx.data_length_code = 8;
        acc::encode_status(out, counter, tx.data);
        counter = (counter + 1) & 0x0F;
        twai_transmit(&tx, 0);  // never block the control loop; a full queue drops the frame

        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(20));
    }
}

static void recover_bus_if_needed() {
    twai_status_info_t st;
    if (twai_get_status_info(&st) != ESP_OK) return;
    if (st.state == TWAI_STATE_BUS_OFF) {
        Serial.println("[CAN] bus-off, starting recovery");
        twai_initiate_recovery();
    } else if (st.state == TWAI_STATE_STOPPED) {
        twai_start();
    }
}

void setup() {
    Serial.begin(115200);
    g_inputs_mutex = xSemaphoreCreateMutex();

    twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(CAN_TX_PIN, CAN_RX_PIN, TWAI_MODE_NORMAL);
    g.rx_queue_len = 32;
    twai_timing_config_t t = TWAI_TIMING_CONFIG_500KBITS();
    // Hardware acceptance filter could restrict to 0x100-0x120; accept all and filter in software for clarity.
    twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
    if (twai_driver_install(&g, &t, &f) != ESP_OK || twai_start() != ESP_OK) {
        Serial.println("[CAN] driver start failed - check wiring");
        for (;;) delay(1000);
    }
    Serial.println("[CAN] ACC ECU running at 500 kbit/s");

    xTaskCreatePinnedToCore(rx_task, "rx", 4096, nullptr, 5, nullptr, 1);
    xTaskCreatePinnedToCore(control_task, "ctrl", 4096, nullptr, 6, nullptr, 1);
}

void loop() {
    recover_bus_if_needed();
    delay(500);
}
