// ESP -> Pi message format, v1.1 (wire format version 1). See protocol/SPEC.md.
// Keep in sync with protocol/codec.py.
#pragma once

#include <stdint.h>

#define CSI_PROTO_MAGIC 0xC51A
#define CSI_PROTO_VERSION 1
#define CSI_PROTO_UDP_PORT 5005
#define CSI_PROTO_HELLO_PORT 5006  // Pi -> ESP broadcast: "send to my IP"

enum csi_msg_type {
    CSI_MSG_CSI = 1,
    CSI_MSG_HEARTBEAT = 2,
    CSI_MSG_HELLO = 3,  // Pi -> ESP, header only
};

enum csi_rate_mode {
    CSI_RATE_LOW = 0,   // 50 /s
    CSI_RATE_HIGH = 1,  // 500 /s
};

enum csi_ltf_type {
    CSI_LTF_LLTF = 0,
    CSI_LTF_HT = 1,
    CSI_LTF_VHT = 2,
    CSI_LTF_HE = 3,
    CSI_LTF_UNKNOWN = 255,
};

#define CSI_FLAG_VALID (1u << 0)
#define CSI_FLAG_FIRST_WORD_INVALID (1u << 1)
#define CSI_FLAG_BEAMFORMED (1u << 2)  /* HE-SU: HE-SIG-A2 B10 */
#define CSI_FLAG_STBC (1u << 3)        /* HE-SU: HE-SIG-A2 B9 */
#define CSI_FLAG_BEAM_CHANGE (1u << 4) /* HE-SU: HE-SIG-A1 B1 */

typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t msg_type;
    uint8_t rx_id;
    uint8_t rate_mode;
    uint16_t reserved;
    uint32_t seq;
} csi_header_t;  // 12 bytes

typedef struct __attribute__((packed)) {
    csi_header_t hdr;
    uint32_t esp_time_us;
    int8_t rssi;
    int8_t noise_floor;
    uint8_t channel;
    uint8_t bandwidth_mhz;
    uint8_t ltf_type;
    uint8_t flags;
    uint16_t n_sub;
    int8_t csi[];  // 2 * n_sub values, [imag, real] per subcarrier
} csi_msg_t;  // 24 bytes + 2 * n_sub

typedef struct __attribute__((packed)) {
    csi_header_t hdr;
    uint32_t esp_time_us;
    uint32_t uptime_s;
    uint32_t csi_count;
    uint32_t drop_count;
    int8_t ap_rssi;
    uint8_t reserved;
} csi_heartbeat_t;  // 30 bytes

_Static_assert(sizeof(csi_header_t) == 12, "header size");
_Static_assert(sizeof(csi_msg_t) == 24, "csi msg size");
_Static_assert(sizeof(csi_heartbeat_t) == 30, "heartbeat size");
