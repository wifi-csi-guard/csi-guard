// csi-guard receiver: ping the router, take CSI from its HE replies, send it to the Pi over UDP.
// Message format: protocol/SPEC.md (v1.1). Why these Wi-Fi settings: firmware/README.md.
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "esp_wifi_he_types.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include "ping/ping_sock.h"
#include "protocol_examples_common.h"

#include "csi_packet.h"

#define HE20_CSI_LEN 490  // 245 subcarriers x [imag, real] i8
#define QUEUE_LEN    64   // ~0.6 s at 100 /s

static const char *TAG = "rx_collector";

typedef struct {
    uint32_t esp_time_us;
    int8_t rssi;
    int8_t noise_floor;
    uint8_t channel;
    uint8_t flags;
    int8_t csi[HE20_CSI_LEN];
} csi_item_t;

static QueueHandle_t s_queue;
static uint8_t s_bssid[6];
static uint32_t s_queue_drops;  // written by the Wi-Fi task (CSI callback)
static uint32_t s_send_fails;   // written by the sender task
static uint32_t s_csi_sent;     // written by the sender task
static uint32_t s_seq;          // CSI and HEARTBEAT share it (SPEC), sender task only

// Runs in the Wi-Fi task: filter and copy only, never block or send here.
static void csi_cb(void *ctx, wifi_csi_info_t *info)
{
    const wifi_pkt_rx_ctrl_t *rx = &info->rx_ctrl;
    if (memcmp(info->mac, s_bssid, 6) != 0 || rx->cur_bb_format != RX_BB_FORMAT_HE_SU ||
        info->len != HE20_CSI_LEN) {
        return;  // other stations, beacons (12-bit LLTF), other formats
    }
    csi_item_t item = {
        .esp_time_us = rx->timestamp,
        .rssi = rx->rssi,
        .noise_floor = rx->noise_floor,
        .channel = rx->channel,
        .flags = (rx->rx_channel_estimate_info_vld ? CSI_FLAG_VALID : 0) |
                 (info->first_word_invalid ? CSI_FLAG_FIRST_WORD_INVALID : 0),
    };
    memcpy(item.csi, info->buf, HE20_CSI_LEN);
    if (xQueueSend(s_queue, &item, 0) != pdTRUE) {
        s_queue_drops++;
    }
}

static void fill_header(csi_header_t *h, uint8_t msg_type)
{
    h->magic = CSI_PROTO_MAGIC;
    h->version = CSI_PROTO_VERSION;
    h->msg_type = msg_type;
    h->rx_id = CONFIG_CSI_GUARD_RX_ID;
    h->rate_mode = CSI_RATE_LOW;  // fixed rate until adaptive collection exists
    h->reserved = 0;
    h->seq = s_seq++;
}

static void send_heartbeat(int sock, const struct sockaddr_in *dst)
{
    csi_heartbeat_t hb = {0};
    fill_header(&hb.hdr, CSI_MSG_HEARTBEAT);
    int64_t now = esp_timer_get_time();
    hb.esp_time_us = (uint32_t)now;
    hb.uptime_s = (uint32_t)(now / 1000000);
    hb.csi_count = s_csi_sent;
    hb.drop_count = s_queue_drops + s_send_fails;
    wifi_ap_record_t ap;
    hb.ap_rssi = esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0;
    sendto(sock, &hb, sizeof(hb), 0, (const struct sockaddr *)dst, sizeof(*dst));
    ESP_LOGI(TAG, "sent %lu CSI, dropped %lu (queue %lu, send %lu), ap_rssi %d",
             (unsigned long)hb.csi_count, (unsigned long)hb.drop_count,
             (unsigned long)s_queue_drops, (unsigned long)s_send_fails, hb.ap_rssi);
}

// Pi broadcasts HELLO every second (SPEC); follow the IP it comes from. True if it changed.
static bool poll_hello(int sock, struct sockaddr_in *dst)
{
    csi_header_t h;
    struct sockaddr_in from;
    socklen_t from_len = sizeof(from);
    bool changed = false;
    while (recvfrom(sock, &h, sizeof(h), MSG_DONTWAIT, (struct sockaddr *)&from, &from_len) == sizeof(h)) {
        from_len = sizeof(from);
        if (h.magic != CSI_PROTO_MAGIC || h.version != CSI_PROTO_VERSION || h.msg_type != CSI_MSG_HELLO) {
            continue;
        }
        if (dst->sin_addr.s_addr != from.sin_addr.s_addr) {
            dst->sin_addr = from.sin_addr;
            changed = true;
        }
    }
    return changed;
}

// Owns the sockets and seq: drains the queue and sends a HEARTBEAT every second.
static void sender_task(void *arg)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    struct sockaddr_in dst = {
        .sin_family = AF_INET,
        .sin_port = htons(CONFIG_CSI_GUARD_PI_PORT),
    };
    inet_pton(AF_INET, CONFIG_CSI_GUARD_PI_IP, &dst.sin_addr);  // empty -> 0, wait for HELLO

    int hello_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    struct sockaddr_in hello_addr = {
        .sin_family = AF_INET,
        .sin_port = htons(CSI_PROTO_HELLO_PORT),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    bind(hello_sock, (struct sockaddr *)&hello_addr, sizeof(hello_addr));
    ESP_LOGI(TAG, "rx_id %d, waiting for HELLO on port %d%s", CONFIG_CSI_GUARD_RX_ID, CSI_PROTO_HELLO_PORT,
             dst.sin_addr.s_addr ? " (fixed IP set, sending already)" : "");

    static uint8_t pkt[sizeof(csi_msg_t) + HE20_CSI_LEN];
    csi_msg_t *msg = (csi_msg_t *)pkt;
    csi_item_t item;
    int64_t next_hb = esp_timer_get_time();

    for (;;) {
        if (poll_hello(hello_sock, &dst)) {
            char ip[16];
            inet_ntop(AF_INET, &dst.sin_addr, ip, sizeof(ip));
            ESP_LOGI(TAG, "HELLO from %s, sending there on port %d", ip, CONFIG_CSI_GUARD_PI_PORT);
        }
        int64_t now = esp_timer_get_time();
        if (now >= next_hb) {
            if (dst.sin_addr.s_addr) {
                send_heartbeat(sock, &dst);
            }
            next_hb += 1000000;
            continue;
        }
        if (xQueueReceive(s_queue, &item, pdMS_TO_TICKS((next_hb - now) / 1000) + 1) != pdTRUE) {
            continue;
        }
        if (!dst.sin_addr.s_addr) {
            continue;  // nobody to send to yet; drop without counting
        }
        fill_header(&msg->hdr, CSI_MSG_CSI);
        msg->esp_time_us = item.esp_time_us;
        msg->rssi = item.rssi;
        msg->noise_floor = item.noise_floor;
        msg->channel = item.channel;
        msg->bandwidth_mhz = 20;
        msg->ltf_type = CSI_LTF_HE;
        msg->flags = item.flags;
        msg->n_sub = HE20_CSI_LEN / 2;
        memcpy(msg->csi, item.csi, HE20_CSI_LEN);
        if (sendto(sock, pkt, sizeof(pkt), 0, (struct sockaddr *)&dst, sizeof(dst)) < 0) {
            s_send_fails++;
        } else {
            s_csi_sent++;
        }
    }
}

static void csi_start(void)
{
    // Wi-Fi 6 routers answer pings in HE SU and beamform them; without su + beamformed
    // only beacons produce CSI (~3 /s). See firmware/README.md.
    wifi_csi_config_t cfg = {
        .enable = true,
        .acquire_csi_legacy = true,
        .acquire_csi_force_lltf = false,
        .acquire_csi_ht20 = true,
        .acquire_csi_ht40 = true,
        .acquire_csi_vht = true,
        .acquire_csi_su = true,
        .acquire_csi_mu = true,
        .acquire_csi_dcm = true,
        .acquire_csi_beamformed = true,
        .acquire_csi_he_stbc_mode = 2,
        .val_scale_cfg = 0,
        .dump_ack_en = false,
    };
    // promiscuous was on in the build that worked; not yet known whether it is needed
    const wifi_promiscuous_filter_t filter = {.filter_mask = WIFI_PROMIS_FILTER_MASK_ALL};
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filter));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

static void ping_start(void)
{
    esp_netif_ip_info_t ip;
    esp_netif_get_ip_info(esp_netif_get_handle_from_ifkey("WIFI_STA_DEF"), &ip);

    esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
    cfg.count = 0;  // forever
    cfg.interval_ms = 1000 / CONFIG_CSI_GUARD_PING_HZ;
    cfg.timeout_ms = 20;  // default 1000 ms stalls the loop whenever one reply is lost
    cfg.data_size = 1;
    cfg.task_stack_size = 3072;
    cfg.target_addr.type = ESP_IPADDR_TYPE_V4;
    cfg.target_addr.u_addr.ip4.addr = ip.gw.addr;

    esp_ping_callbacks_t cbs = {0};
    esp_ping_handle_t ping;
    ESP_ERROR_CHECK(esp_ping_new_session(&cfg, &cbs, &ping));
    ESP_ERROR_CHECK(esp_ping_start(ping));
    ESP_LOGI(TAG, "ip " IPSTR ", pinging gateway " IPSTR " at %d Hz", IP2STR(&ip.ip), IP2STR(&ip.gw),
             CONFIG_CSI_GUARD_PING_HZ);
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    ESP_ERROR_CHECK(example_connect());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));  // modem sleep makes rx timestamps imprecise

    wifi_ap_record_t ap;
    ESP_ERROR_CHECK(esp_wifi_sta_get_ap_info(&ap));
    memcpy(s_bssid, ap.bssid, sizeof(s_bssid));
    ESP_LOGI(TAG, "router " MACSTR ", channel %d", MAC2STR(s_bssid), ap.primary);

    s_queue = xQueueCreate(QUEUE_LEN, sizeof(csi_item_t));
    xTaskCreate(sender_task, "csi_sender", 4096, NULL, 5, NULL);
    csi_start();
    ping_start();
}
