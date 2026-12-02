// csi-guard receiver: ping the router, take CSI from its replies, send it to the Pi over UDP.
// Message format: protocol/SPEC.md. Why these Wi-Fi settings: firmware/README.md.
//
// Wi-Fi credentials live in NVS; type `wifi <ssid> <password>` on the USB console to change them.
// The ping rate too: `ping <hz>`. Only the router's frames addressed to this board are used:
// with several receivers, replies meant for the others arrive with a different channel shape.
// The Pi is found by its HELLO broadcast. Each second one status line is printed.
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "driver/usb_serial_jtag.h"
#include "esp_console.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "esp_wifi_he_types.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "ping/ping_sock.h"
#include "network_provisioning/manager.h"
#include "network_provisioning/scheme_ble.h"

#include "csi_packet.h"

#define CSI_MAX_LEN  512  // HE20 is 490 bytes; longer frames are counted and dropped
#define QUEUE_LEN    64   // ~0.6 s at 100 /s
#define LOCK_FRAMES  100  // router frames looked at before choosing the format to send
#define N_FORMATS    12   // RX_BB_FORMAT_* values are below this
#define NO_FORMAT    0xFF
#define WIFI_GOT_IP  BIT0
#define NVS_NS       "csiguard"
// Bluetooth Wi-Fi setup (Espressif's "ESP BLE Provisioning" app): when no Wi-Fi is saved or the saved
// one can't be joined, the board advertises as PROV_CARE_<A/B/C> for PROV_WINDOW_MS, then retries.
#define PROV_POP       "wificare"  // proof of possession the app asks for
#define PROV_WINDOW_MS (3 * 60 * 1000)
#define PROV_DONE      BIT0

static const char *TAG = "rx_collector";

typedef struct {
    uint32_t esp_time_us;
    int8_t rssi;
    int8_t noise_floor;
    uint8_t channel;
    uint8_t bandwidth_mhz;
    uint8_t ltf_type;
    uint8_t flags;
    uint16_t len;
    int8_t csi[CSI_MAX_LEN];
} csi_item_t;

static QueueHandle_t s_queue;
static EventGroupHandle_t s_wifi_events;
static uint8_t s_bssid[6];
static uint8_t s_own_mac[6];  // CSI only from router frames sent to us (see csi_cb)

// Written by the Wi-Fi task (CSI callback); per-second ones are read and reset by the status line.
static volatile uint32_t s_fmt_count[N_FORMATS];  // router frames per rx format, this second
static volatile uint32_t s_other_mac, s_to_others, s_too_long, s_queue_drops;
static volatile uint8_t s_lock_fmt = NO_FORMAT;
static volatile uint16_t s_lock_len;
static uint16_t s_cand_len[N_FORMATS], s_cand_count[N_FORMATS];
static uint32_t s_cand_total;

static volatile uint32_t s_ping_ok, s_ping_lost;  // ping task, this second
static uint32_t s_send_fails, s_csi_sent;         // sender task
static uint32_t s_seq;                            // CSI and HEARTBEAT share it (SPEC), sender task only
static uint16_t s_ping_hz = CONFIG_CSI_GUARD_PING_HZ;  // NVS "ping_hz" overrides it

static const char *fmt_name(uint8_t f)
{
    static const char *names[N_FORMATS] = {"11b", "legacy", "HT", "VHT", "HE-SU", "HE-MU",
                                           "HE-ERSU", "HE-TB", "?", "?", "?", "VHT-MU"};
    return f < N_FORMATS ? names[f] : "?";
}

static uint8_t ltf_of(uint8_t fmt)
{
    if (fmt == RX_BB_FORMAT_HT) {
        return CSI_LTF_HT;
    }
    if (fmt == RX_BB_FORMAT_VHT || fmt == RX_BB_FORMAT_VHT_MU) {
        return CSI_LTF_VHT;
    }
    return CSI_LTF_HE;
}

// Routers differ (Wi-Fi 6 -> HE, older -> HT/VHT), and the Pi needs one subcarrier count per
// receiver, so send only the format (and length) the router used most in the first frames.
static void choose_format(uint8_t fmt, uint16_t len)
{
    if (s_cand_count[fmt] == 0) {
        s_cand_len[fmt] = len;
    }
    if (len != s_cand_len[fmt]) {
        return;
    }
    s_cand_count[fmt]++;
    if (++s_cand_total < LOCK_FRAMES) {
        return;
    }
    uint8_t best = 0;
    for (uint8_t f = 1; f < N_FORMATS; f++) {
        if (s_cand_count[f] > s_cand_count[best]) {
            best = f;
        }
    }
    s_lock_len = s_cand_len[best];
    s_lock_fmt = best;  // last: the callback reads it
}

// HE-SU SIG-A bits that change the CSI without anything moving: a beamformed frame carries the
// router's steering, which it updates on its own (S105: 40-65 % of empty-room frames had a different
// shape). Recorded per packet so the Pi can tell them apart.
static uint8_t he_flags(uint8_t fmt, const wifi_pkt_rx_ctrl_t *rx)
{
    if (fmt != RX_BB_FORMAT_HE_SU) {
        return 0;
    }
    return ((rx->he_siga2 >> 10) & 1 ? CSI_FLAG_BEAMFORMED : 0) |
           ((rx->he_siga2 >> 9) & 1 ? CSI_FLAG_STBC : 0) |
           ((rx->he_siga1 >> 1) & 1 ? CSI_FLAG_BEAM_CHANGE : 0);
}

// Runs in the Wi-Fi task: filter and copy only, never block or send here.
static void csi_cb(void *ctx, wifi_csi_info_t *info)
{
    const wifi_pkt_rx_ctrl_t *rx = &info->rx_ctrl;
    if (memcmp(info->mac, s_bssid, 6) != 0) {
        s_other_mac++;
        return;
    }
    // Replies to other receivers' pings also come from the router, but their CSI looks different
    // (2026-11-03: with 3 boards ~30 % of frames were isolated outliers vs 0 % with one board).
    if (memcmp(info->dmac, s_own_mac, 6) != 0) {
        s_to_others++;
        return;
    }
    uint8_t fmt = rx->cur_bb_format;
    if (fmt >= N_FORMATS) {
        return;
    }
    s_fmt_count[fmt]++;
    if (fmt == RX_BB_FORMAT_11B || fmt == RX_BB_FORMAT_11G) {
        return;  // C5 gives 12-bit LLTF here, not i8 (SPEC): never sent
    }
    if (info->len > CSI_MAX_LEN) {
        s_too_long++;
        return;
    }
    if (s_lock_fmt == NO_FORMAT) {
        choose_format(fmt, info->len);
        return;
    }
    if (fmt != s_lock_fmt || info->len != s_lock_len) {
        return;
    }
    csi_item_t item = {
        .esp_time_us = rx->timestamp,
        .rssi = rx->rssi,
        .noise_floor = rx->noise_floor,
        .channel = rx->channel,
        .bandwidth_mhz = rx->second ? 40 : 20,
        .ltf_type = ltf_of(fmt),
        .flags = (rx->rx_channel_estimate_info_vld ? CSI_FLAG_VALID : 0) |
                 (info->first_word_invalid ? CSI_FLAG_FIRST_WORD_INVALID : 0) | he_flags(fmt, rx),
        .len = info->len,
    };
    memcpy(item.csi, info->buf, info->len);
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
}

// One line per second: what the router sends, what we forward, and where.
static void log_status(const struct sockaddr_in *dst, uint32_t sent_this_s)
{
    char formats[96] = "";
    size_t n = 0;
    for (uint8_t f = 0; f < N_FORMATS; f++) {
        uint32_t c = s_fmt_count[f];
        s_fmt_count[f] = 0;
        if (c && n < sizeof(formats)) {
            n += snprintf(formats + n, sizeof(formats) - n, " %s=%lu", fmt_name(f), (unsigned long)c);
        }
    }
    uint32_t other = s_other_mac, to_others = s_to_others, ok = s_ping_ok, lost = s_ping_lost;
    s_other_mac = s_to_others = s_ping_ok = s_ping_lost = 0;

    char sending[48];
    if (s_lock_fmt == NO_FORMAT) {
        snprintf(sending, sizeof(sending), "choosing format (%lu/%d)", (unsigned long)s_cand_total, LOCK_FRAMES);
    } else {
        snprintf(sending, sizeof(sending), "%s %u sub", fmt_name(s_lock_fmt), s_lock_len / 2);
    }
    char to[24] = "waiting for HELLO";
    if (dst->sin_addr.s_addr) {
        inet_ntop(AF_INET, &dst->sin_addr, to, sizeof(to));
    }
    ESP_LOGI(TAG, "router/s:%s | to others %lu | other MACs %lu | send %s | ping ok %lu lost %lu | sent %lu/s, dropped %lu | -> %s",
             n ? formats : " none", (unsigned long)to_others, (unsigned long)other, sending, (unsigned long)ok, (unsigned long)lost,
             (unsigned long)sent_this_s, (unsigned long)(s_queue_drops + s_send_fails + s_too_long), to);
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

// Owns the sockets and seq: drains the queue, sends a HEARTBEAT and a status line every second.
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

    static uint8_t pkt[sizeof(csi_msg_t) + CSI_MAX_LEN];
    csi_msg_t *msg = (csi_msg_t *)pkt;
    csi_item_t item;
    int64_t next_s = esp_timer_get_time() + 1000000;
    uint32_t sent_at_last_s = 0;

    for (;;) {
        if (poll_hello(hello_sock, &dst)) {
            char ip[16];
            inet_ntop(AF_INET, &dst.sin_addr, ip, sizeof(ip));
            ESP_LOGI(TAG, "HELLO from %s, sending there", ip);
        }
        int64_t now = esp_timer_get_time();
        if (now >= next_s) {
            if (dst.sin_addr.s_addr) {
                send_heartbeat(sock, &dst);
            }
            log_status(&dst, s_csi_sent - sent_at_last_s);
            sent_at_last_s = s_csi_sent;
            next_s += 1000000;
            continue;
        }
        if (xQueueReceive(s_queue, &item, pdMS_TO_TICKS((next_s - now) / 1000) + 1) != pdTRUE) {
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
        msg->bandwidth_mhz = item.bandwidth_mhz;
        msg->ltf_type = item.ltf_type;
        msg->flags = item.flags;
        msg->n_sub = item.len / 2;
        memcpy(msg->csi, item.csi, item.len);
        if (sendto(sock, pkt, sizeof(csi_msg_t) + item.len, 0, (struct sockaddr *)&dst, sizeof(dst)) < 0) {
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
        // 0 = the complete HE-LTF1. 2 sampled LTF1 and LTF2 alternately, i.e. neighbouring subcarriers
        // from two space-time streams, so STBC frames of an empty room changed shape packet to packet.
        .acquire_csi_he_stbc_mode = 0,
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

static void on_ping_ok(esp_ping_handle_t hdl, void *args) { s_ping_ok++; }
static void on_ping_lost(esp_ping_handle_t hdl, void *args) { s_ping_lost++; }

static void ping_start(void)
{
    esp_netif_ip_info_t ip;
    esp_netif_get_ip_info(esp_netif_get_handle_from_ifkey("WIFI_STA_DEF"), &ip);

    esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
    cfg.count = 0;  // forever
    cfg.interval_ms = 1000 / s_ping_hz;
    cfg.timeout_ms = 20;  // default 1000 ms stalls the loop whenever one reply is lost
    cfg.data_size = 1;
    cfg.task_stack_size = 3072;
    cfg.target_addr.type = ESP_IPADDR_TYPE_V4;
    cfg.target_addr.u_addr.ip4.addr = ip.gw.addr;

    esp_ping_callbacks_t cbs = {.on_ping_success = on_ping_ok, .on_ping_timeout = on_ping_lost};
    esp_ping_handle_t ping;
    ESP_ERROR_CHECK(esp_ping_new_session(&cfg, &cbs, &ping));
    ESP_ERROR_CHECK(esp_ping_start(ping));
    ESP_LOGI(TAG, "ip " IPSTR ", pinging gateway " IPSTR " at %u Hz", IP2STR(&ip.ip), IP2STR(&ip.gw),
             s_ping_hz);
}

// ---- Wi-Fi credentials and ping rate: NVS, falling back to menuconfig defaults ----

static void load_ping_hz(void)
{
    nvs_handle_t h;
    uint16_t hz;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        return;
    }
    if (nvs_get_u16(h, "ping_hz", &hz) == ESP_OK && hz >= 1 && hz <= 1000) {
        s_ping_hz = hz;
    }
    nvs_close(h);
}

static int cmd_ping(int argc, char **argv)
{
    if (argc == 1) {
        printf("ping %u Hz (default %d). Change: ping <hz>\n", s_ping_hz, CONFIG_CSI_GUARD_PING_HZ);
        return 0;
    }
    int hz = atoi(argv[1]);
    if (argc != 2 || hz < 1 || hz > 1000) {
        printf("usage: ping <hz>    1..1000 (CSI per second from this board's own replies)\n");
        return 1;
    }
    nvs_handle_t h;
    ESP_ERROR_CHECK(nvs_open(NVS_NS, NVS_READWRITE, &h));
    ESP_ERROR_CHECK(nvs_set_u16(h, "ping_hz", (uint16_t)hz));
    ESP_ERROR_CHECK(nvs_commit(h));
    nvs_close(h);
    printf("saved ping %d Hz, restarting\n", hz);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(200));
    esp_restart();
    return 0;
}

static void load_credentials(char *ssid, size_t ssid_len, char *pass, size_t pass_len)
{
    strlcpy(ssid, CONFIG_CSI_GUARD_WIFI_SSID, ssid_len);
    strlcpy(pass, CONFIG_CSI_GUARD_WIFI_PASSWORD, pass_len);
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        return;  // nothing saved yet
    }
    size_t n = ssid_len;
    if (nvs_get_str(h, "ssid", ssid, &n) == ESP_OK) {
        n = pass_len;
        if (nvs_get_str(h, "pass", pass, &n) != ESP_OK) {
            pass[0] = '\0';
        }
    }
    nvs_close(h);
}

static void save_credentials(const char *ssid, const char *pass)
{
    nvs_handle_t h;
    ESP_ERROR_CHECK(nvs_open(NVS_NS, NVS_READWRITE, &h));
    ESP_ERROR_CHECK(nvs_set_str(h, "ssid", ssid));
    ESP_ERROR_CHECK(nvs_set_str(h, "pass", pass));
    ESP_ERROR_CHECK(nvs_commit(h));
    nvs_close(h);
}

static int cmd_wifi(int argc, char **argv)
{
    if (argc < 2 || argc > 3) {
        printf("usage: wifi <ssid> [password]    (spaces: wifi \"My WiFi\" \"my pass\")\n");
        return 1;
    }
    if (strlen(argv[1]) > 32 || (argc == 3 && strlen(argv[2]) > 64)) {
        printf("ssid max 32, password max 64 characters\n");
        return 1;
    }
    save_credentials(argv[1], argc == 3 ? argv[2] : "");
    printf("saved Wi-Fi \"%s\", restarting\n", argv[1]);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(200));
    esp_restart();
    return 0;
}

// On a power bank or charger no host reads the USB console: its TX buffer fills, and the next log
// line blocks forever, stopping the sender task while Wi-Fi still answers pings. With no host
// (no USB SOF packets) log lines are dropped instead.
static int log_if_host(const char *fmt, va_list args)
{
    return usb_serial_jtag_is_connected() ? vprintf(fmt, args) : 0;
}

static void console_start(void)
{
    esp_console_repl_t *repl = NULL;
    esp_console_repl_config_t repl_cfg = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    repl_cfg.prompt = "csi-guard>";
    esp_console_dev_usb_serial_jtag_config_t dev_cfg = ESP_CONSOLE_DEV_USB_SERIAL_JTAG_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_console_new_repl_usb_serial_jtag(&dev_cfg, &repl_cfg, &repl));
    esp_log_set_vprintf(log_if_host);  // the REPL's driver blocks writes until a host reads them
    const esp_console_cmd_t cmds[] = {
        {
            .command = "wifi",
            .help = "Save the Wi-Fi to join and restart: wifi <ssid> [password]",
            .func = cmd_wifi,
        },
        {
            .command = "ping",
            .help = "Show, or save and restart with, the ping rate: ping [hz]",
            .func = cmd_ping,
        },
    };
    for (size_t i = 0; i < sizeof(cmds) / sizeof(cmds[0]); i++) {
        ESP_ERROR_CHECK(esp_console_cmd_register(&cmds[i]));
    }
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}

static void wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        memcpy(s_bssid, ((wifi_event_sta_connected_t *)data)->bssid, sizeof(s_bssid));
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_events, WIFI_GOT_IP);
        esp_wifi_connect();  // keep trying; the driver paces the attempts
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_wifi_events, WIFI_GOT_IP);
    }
}

static void wifi_start(const char *ssid, const char *pass)
{
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event, NULL));

    wifi_config_t cfg = {0};
    strlcpy((char *)cfg.sta.ssid, ssid, sizeof(cfg.sta.ssid));
    strlcpy((char *)cfg.sta.password, pass, sizeof(cfg.sta.password));
    cfg.sta.threshold.authmode = pass[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;  // WPA2 or better
    cfg.sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH;
    // Don't offer to be a beamformee: a router then sends to this board without steering. Beamformed
    // frames carry the router's steering matrix, which it updates by itself, so an empty room's CSI
    // switched shape every few packets (home LG U+ router: 11-52 % of frames, S106).
    cfg.sta.he_su_beamformee_disabled = 1;
    cfg.sta.he_trig_su_bmforming_feedback_disabled = 1;
    cfg.sta.he_trig_mu_bmforming_partial_feedback_disabled = 1;
    cfg.sta.vht_su_beamformee_disabled = 1;
    cfg.sta.vht_mu_beamformee_disabled = 1;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, s_own_mac));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));  // modem sleep makes rx timestamps imprecise
}

// ---- Bluetooth Wi-Fi setup: only when needed, then a restart, so Bluetooth never runs next to CSI ----

static EventGroupHandle_t s_prov_events;
static wifi_sta_config_t s_prov_cfg;

// A failed join leaves NVS "prov" set and restarts into setup. It is cleared here, so the next power
// cycle tries the saved Wi-Fi again (a router that was only switched off).
static bool take_prov_request(void)
{
    nvs_handle_t h;
    uint8_t v = 0;
    if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK) {
        return false;
    }
    if (nvs_get_u8(h, "prov", &v) == ESP_OK && v) {
        nvs_erase_key(h, "prov");
        nvs_commit(h);
    }
    nvs_close(h);
    return v != 0;
}

static void request_prov_and_restart(void)
{
    nvs_handle_t h;
    ESP_ERROR_CHECK(nvs_open(NVS_NS, NVS_READWRITE, &h));
    ESP_ERROR_CHECK(nvs_set_u8(h, "prov", 1));
    ESP_ERROR_CHECK(nvs_commit(h));
    nvs_close(h);
    vTaskDelay(pdMS_TO_TICKS(200));
    esp_restart();
}

static void prov_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    switch (id) {
    case NETWORK_PROV_WIFI_CRED_RECV:
        s_prov_cfg = *(wifi_sta_config_t *)data;
        break;
    case NETWORK_PROV_WIFI_CRED_FAIL:
        ESP_LOGW(TAG, "Bluetooth setup: cannot join that Wi-Fi. Check the password and send it again");
        network_prov_mgr_reset_wifi_sm_state_on_failure();
        break;
    case NETWORK_PROV_WIFI_CRED_SUCCESS: {
        char ssid[33] = {0}, pass[65] = {0};
        memcpy(ssid, s_prov_cfg.ssid, sizeof(s_prov_cfg.ssid));
        memcpy(pass, s_prov_cfg.password, sizeof(s_prov_cfg.password));
        save_credentials(ssid, pass);  // the same keys `wifi` uses: the normal boot path joins it
        ESP_LOGI(TAG, "Bluetooth setup: joined \"%s\", saved", ssid);
        break;
    }
    case NETWORK_PROV_END:
        xEventGroupSetBits(s_prov_events, PROV_DONE);
        break;
    default:
        break;
    }
}

static void provision_over_ble(void)
{
    s_prov_events = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_event_handler_register(NETWORK_PROV_EVENT, ESP_EVENT_ANY_ID, prov_event, NULL));
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    network_prov_mgr_config_t cfg = {
        .scheme = network_prov_scheme_ble,
        .scheme_event_handler = NETWORK_PROV_SCHEME_BLE_EVENT_HANDLER_FREE_BTDM,
    };
    ESP_ERROR_CHECK(network_prov_mgr_init(cfg));
    char name[16];
    snprintf(name, sizeof(name), "PROV_CARE_%c", 'A' + (CONFIG_CSI_GUARD_RX_ID - 1) % 26);  // rx 1/2/3 = A/B/C
    ESP_ERROR_CHECK(network_prov_mgr_start_provisioning(NETWORK_PROV_SECURITY_1, (const void *)PROV_POP, name, NULL));
    ESP_LOGI(TAG, "Bluetooth Wi-Fi setup for %d min: in the ESP BLE Provisioning app pick %s, code %s "
             "(or type: wifi <ssid> <password>)", PROV_WINDOW_MS / 60000, name, PROV_POP);
    xEventGroupWaitBits(s_prov_events, PROV_DONE, pdFALSE, pdTRUE, pdMS_TO_TICKS(PROV_WINDOW_MS));
    vTaskDelay(pdMS_TO_TICKS(500));  // let the app read the result
    esp_restart();  // back to the normal boot: join the saved Wi-Fi with Bluetooth off
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    console_start();  // first, so `wifi` works even when joining fails

    char ssid[33], pass[65];
    load_credentials(ssid, sizeof(ssid), pass, sizeof(pass));
    load_ping_hz();
    if (!ssid[0] || take_prov_request()) {
        provision_over_ble();  // restarts when done or after PROV_WINDOW_MS; the console keeps working meanwhile
    }
    ESP_LOGI(TAG, "rx_id %d, joining \"%s\" (to change: wifi <ssid> <password>)", CONFIG_CSI_GUARD_RX_ID, ssid);

    s_wifi_events = xEventGroupCreate();
    s_queue = xQueueCreate(QUEUE_LEN, sizeof(csi_item_t));
    wifi_start(ssid, pass);
    if (!(xEventGroupWaitBits(s_wifi_events, WIFI_GOT_IP, pdFALSE, pdTRUE, pdMS_TO_TICKS(20000)) & WIFI_GOT_IP)) {
        // moved to another place, or the password changed: set it up again over Bluetooth
        ESP_LOGW(TAG, "cannot join \"%s\". Restarting into Bluetooth Wi-Fi setup (or type: wifi <ssid> <password>)", ssid);
        request_prov_and_restart();
    }
    ESP_LOGI(TAG, "joined, router " MACSTR, MAC2STR(s_bssid));

    xTaskCreate(sender_task, "csi_sender", 4096, NULL, 5, NULL);
    csi_start();
    ping_start();
}
