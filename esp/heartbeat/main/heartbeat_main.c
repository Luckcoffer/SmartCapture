/*
 * ESP-IDF 最小固件：ESP32 连计算端手机热点 -> HTTP 心跳/回执 + UDP 广播被发现。
 *
 * HTTP (默认端口 8080):
 *   GET /                         服务信息
 *   GET /api/ping?seq=N           回 {"ok":true,"type":"pong","seq":N,"uptime_ms":...,"free_heap":...,"rssi":...}
 *   GET /api/status               设备/网络/运行状态
 *   GET /api/servo                UDP 跟拍接收状态（目标角/是否保持/最后包年龄/计数）
 *   GET /api/vision               UDP 视觉反馈 v2 接收/转发状态（五测量值/pose_valid/计数）
 *
 * UDP 广播 (默认端口 8766, 每 2 秒):
 *   {"type":"esp_heartbeat","name":"...","ip":"...","port":8080,"uptime_ms":...,"rssi":...,"free_heap":...}
 *
 * UDP 跟拍接收 (默认 9876, ESP 监听; 冻结协议 v1 = QA W2 文档字段):
 *   {"msg_type":"servo_delta","seq":108,"ts_ms":...,"dx_norm":...,"dy_norm":...,
 *    "yaw_delta_deg":1.48,"pitch_delta_deg":0.0,"in_box60":true,"conf":0.93,"state":"TRACKING"}
 *   只接收/解析/累加目标角/限位/超时标记，并暴露 /api/servo；
 *   PWM、舵机驱动和标定由驱动同学负责。
 *
 * UDP 视觉反馈 v2 (默认 9000, ESP 监听; 可选原样转发):
 *   {"type":"vision_feedback","version":2,"task_id":...,"session_id":...,"target_id":...,
 *    "seq":...,"observation_id":...,"dx":...,"dy":...,"Roll":...,"Pitch":...,"Yaw":...,
 *    "area_ratio":...,"visible":...,"identity_ok":...,"confidence":...,"clipped":...,
 *    "valid":...,"pose_valid":...,"age_ms":...}
 *   只做接收/校验/状态查询(/api/vision)；配置 VISION_FORWARD_ENABLED 后原样 UDP 转发。
 */

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

#include "sdkconfig.h"

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "esp_event.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"

#include "lwip/inet.h"
#include "lwip/sockets.h"

#define TAG "esp_heartbeat"

static httpd_handle_t s_httpd = NULL;

/* ---------------------------------------------------------------- 通用信息读取 */

static long long uptime_ms(void)
{
    return (long long)(esp_timer_get_time() / 1000);
}

static int current_rssi(void)
{
    wifi_ap_record_t ap;
    if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
        return ap.rssi;
    }
    return 0;
}

/* 取 STA 接口当前 IPv4；没有 IP 时返回空串。 */
static void current_ip_str(char *buf, size_t len)
{
    if (len == 0) {
        return;
    }
    buf[0] = '\0';
    esp_netif_t *netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    if (netif == NULL) {
        return;
    }
    esp_netif_ip_info_t info;
    if (esp_netif_get_ip_info(netif, &info) != ESP_OK) {
        return;
    }
    const unsigned char *b = (const unsigned char *)&info.ip.addr;
    snprintf(buf, len, "%u.%u.%u.%u", (unsigned)b[0], (unsigned)b[1],
             (unsigned)b[2], (unsigned)b[3]);
}

/* ---------------------------------------------------------------- 跟拍 UDP 接收（servo_delta） */

typedef struct {
    bool have_packet;
    bool holding;
    int32_t last_seq;
    int64_t last_rx_us;
    int64_t last_track_us;
    double pan_target_deg;
    double tilt_target_deg;
    double last_dx;
    double last_dy;
    double last_delta_pan;
    double last_delta_tilt;
    double last_conf;
    char last_state[24];
    char last_error[32];
    uint32_t rx_packets;
    uint32_t valid_packets;
    uint32_t invalid_packets;
    uint32_t duplicate_packets;
    uint32_t holds;
} servo_state_t;

static servo_state_t s_servo;
static SemaphoreHandle_t s_servo_lock = NULL;

static const char *json_value(const char *json, const char *key)
{
    char pat[48];
    if (snprintf(pat, sizeof(pat), "\"%s\"", key) >= (int)sizeof(pat)) {
        return NULL;
    }
    const char *p = strstr(json, pat);
    if (p == NULL) {
        return NULL;
    }
    p += strlen(pat);
    while (*p && isspace((unsigned char)*p)) {
        p++;
    }
    if (*p != ':') {
        return NULL;
    }
    p++;
    while (*p && isspace((unsigned char)*p)) {
        p++;
    }
    return p;
}

static bool json_number(const char *json, const char *key, double *out)
{
    const char *p = json_value(json, key);
    if (p == NULL) {
        return false;
    }
    char *end = NULL;
    double v = strtod(p, &end);
    if (end == p || !isfinite(v)) {
        return false;
    }
    *out = v;
    return true;
}

static bool json_int32(const char *json, const char *key, int32_t *out)
{
    double v;
    if (!json_number(json, key, &v)) {
        return false;
    }
    if (v < -2147483648.0 || v > 2147483647.0) {
        return false;
    }
    *out = (int32_t)v;
    return true;
}

static bool json_string(const char *json, const char *key, char *out, size_t out_len)
{
    const char *p = json_value(json, key);
    if (p == NULL || *p != '"' || out_len == 0) {
        return false;
    }
    p++;
    size_t i = 0;
    while (*p && *p != '"') {
        if (*p == '\\') {
            p++;
            if (*p == '\0') {
                return false;
            }
        }
        if (i + 1 >= out_len) {
            return false;
        }
        out[i++] = *p++;
    }
    if (*p != '"') {
        return false;
    }
    out[i] = '\0';
    return true;
}

static bool json_bool(const char *json, const char *key, bool *out)
{
    const char *p = json_value(json, key);
    if (p == NULL) {
        return false;
    }
    if (strncmp(p, "true", 4) == 0) {
        *out = true;
        return true;
    }
    if (strncmp(p, "false", 5) == 0) {
        *out = false;
        return true;
    }
    return false;
}

static double clamp_double(double v, double lo, double hi)
{
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

/* 解析一帧只含我们字段的单行 JSON，不引入 cJSON 依赖。 */
static void handle_servo_datagram(const char *json, size_t len)
{
    int64_t now_us = esp_timer_get_time();
    double yaw = 0.0, pitch = 0.0, dx = 0.0, dy = 0.0, conf = 0.0;
    /* 冻结协议 v1：只接受 QA W2 文档字段，不再兼容其它分支的别名。 */
    bool have_yaw = json_number(json, "yaw_delta_deg", &yaw);
    bool have_pitch = json_number(json, "pitch_delta_deg", &pitch);
    bool have_dx = json_number(json, "dx_norm", &dx);
    bool have_dy = json_number(json, "dy_norm", &dy);
    bool have_conf = json_number(json, "conf", &conf);
    (void)len;
    (void)have_dx;
    (void)have_dy;
    (void)have_conf;

    int32_t seq = 0;
    char msg_type[24] = "";
    char state[24] = "";
    bool have_state = json_string(json, "state", state, sizeof(state));
    bool have_seq = json_int32(json, "seq", &seq);
    bool have_msg = json_string(json, "msg_type", msg_type, sizeof(msg_type));
    bool tracking = have_state && (strcmp(state, "TRACKING") == 0);

    xSemaphoreTake(s_servo_lock, portMAX_DELAY);
    s_servo.rx_packets++;
    bool bad = false;
    const char *err = "";
    if (!have_msg || strcmp(msg_type, "servo_delta") != 0) {
        bad = true;
        err = "NOT_SERVO_DELTA";
    } else if (!have_seq) {
        bad = true;
        err = "NO_SEQ";
    } else if (!have_state) {
        bad = true;
        err = "NO_STATE";
    }
    if (!bad) {
        int64_t timeout_us = (int64_t)CONFIG_SERVO_CMD_TIMEOUT_MS * 1000LL;
        bool recent = (now_us - s_servo.last_rx_us) < timeout_us * 10;
        if (s_servo.have_packet && seq <= s_servo.last_seq && recent) {
            s_servo.duplicate_packets++;
            s_servo.last_error[0] = '\0';
            strcpy(s_servo.last_error, "DUP_SEQ");
            xSemaphoreGive(s_servo_lock);
            return;
        }
        s_servo.have_packet = true;
        s_servo.last_seq = seq;
        s_servo.last_rx_us = now_us;
        s_servo.last_dx = dx;
        s_servo.last_dy = dy;
        s_servo.last_conf = conf;
        s_servo.last_delta_pan = have_yaw ? yaw : 0.0;
        s_servo.last_delta_tilt = have_pitch ? pitch : 0.0;
        snprintf(s_servo.last_state, sizeof(s_servo.last_state), "%s", state);
        s_servo.last_error[0] = '\0';

        if (!tracking) {
            s_servo.holding = true;
        } else if (!have_yaw || !have_pitch) {
            s_servo.holding = true;
            strcpy(s_servo.last_state, "NO_DELTA");
            strcpy(s_servo.last_error, "NO_DELTA");
        } else {
            double max_step = (double)CONFIG_SERVO_MAX_STEP_DEG;
            double dpan = clamp_double(yaw, -max_step, max_step);
            double dtilt = clamp_double(pitch, -max_step, max_step);
            bool clamped = (dpan != yaw) || (dtilt != pitch);
            s_servo.pan_target_deg = clamp_double(s_servo.pan_target_deg + dpan,
                                                   CONFIG_SERVO_PAN_MIN_DEG,
                                                   CONFIG_SERVO_PAN_MAX_DEG);
            s_servo.tilt_target_deg = clamp_double(s_servo.tilt_target_deg + dtilt,
                                                    CONFIG_SERVO_TILT_MIN_DEG,
                                                    CONFIG_SERVO_TILT_MAX_DEG);
            s_servo.holding = false;
            s_servo.last_track_us = now_us;
            if (clamped) {
                strcpy(s_servo.last_error, "CLAMPED");
            }
        }
        s_servo.valid_packets++;
        if (s_servo.valid_packets % 30 == 1) {
            ESP_LOGI(TAG, "servo seq=%ld state=%s target=(%.2f,%.2f) holding=%d",
                     (long)s_servo.last_seq, s_servo.last_state,
                     s_servo.pan_target_deg, s_servo.tilt_target_deg,
                     (int)s_servo.holding);
        }
        xSemaphoreGive(s_servo_lock);
        return;
    }

    s_servo.invalid_packets++;
    snprintf(s_servo.last_error, sizeof(s_servo.last_error), "%s", err);
    xSemaphoreGive(s_servo_lock);
    ESP_LOGW(TAG, "invalid servo datagram: %s", err);
}

static void servo_timeout_check(int64_t now_us)
{
    xSemaphoreTake(s_servo_lock, portMAX_DELAY);
    if (s_servo.have_packet && !s_servo.holding) {
        int64_t timeout_us = (int64_t)CONFIG_SERVO_CMD_TIMEOUT_MS * 1000LL;
        if (now_us - s_servo.last_track_us > timeout_us) {
            s_servo.holding = true;
            snprintf(s_servo.last_state, sizeof(s_servo.last_state), "%s", "TIMEOUT_HOLD");
            s_servo.holds++;
            ESP_LOGW(TAG, "servo command timeout > %d ms, holding target (%.2f, %.2f)",
                     CONFIG_SERVO_CMD_TIMEOUT_MS, s_servo.pan_target_deg,
                     s_servo.tilt_target_deg);
        }
    }
    xSemaphoreGive(s_servo_lock);
}

static void servo_udp_task(void *arg)
{
    (void)arg;
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        ESP_LOGE(TAG, "servo UDP socket failed");
        vTaskDelete(NULL);
        return;
    }
    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_port = htons(CONFIG_SERVO_UDP_PORT);
    bind_addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(sock, (struct sockaddr *)&bind_addr, sizeof(bind_addr)) < 0) {
        ESP_LOGE(TAG, "servo UDP bind :%d failed", CONFIG_SERVO_UDP_PORT);
        close(sock);
        vTaskDelete(NULL);
        return;
    }
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 100 * 1000;
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ESP_LOGI(TAG, "servo UDP listening on :%d (receive/parse only, no PWM yet)",
             CONFIG_SERVO_UDP_PORT);

    char buf[1025];
    while (1) {
        struct sockaddr_in src;
        socklen_t src_len = sizeof(src);
        int n = recvfrom(sock, buf, sizeof(buf) - 1, 0, (struct sockaddr *)&src, &src_len);
        if (n > 0) {
            buf[n] = '\0';
            handle_servo_datagram(buf, (size_t)n);
        } else if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
            ESP_LOGW(TAG, "servo recvfrom error: errno=%d", errno);
            vTaskDelay(pdMS_TO_TICKS(100));
        }
        servo_timeout_check(esp_timer_get_time());
    }
}

/* 给 /api/servo 用；调用方保证 buf 足够大。 */
static void servo_status_json(char *buf, size_t buf_len)
{
    xSemaphoreTake(s_servo_lock, portMAX_DELAY);
    int64_t age_ms = -1;
    if (s_servo.have_packet) {
        age_ms = (esp_timer_get_time() - s_servo.last_rx_us) / 1000;
    }
    snprintf(buf, buf_len,
             "{\"ok\":true,\"mode\":\"receive_only\",\"udp_port\":%d,\"timeout_ms\":%d,"
             "\"have_packet\":%s,\"holding\":%s,\"last_state\":\"%s\",\"last_seq\":%ld,"
             "\"last_rx_age_ms\":%lld,\"target_deg\":{\"pan\":%.2f,\"tilt\":%.2f},"
             "\"limits_deg\":{\"pan_min\":%d,\"pan_max\":%d,\"tilt_min\":%d,\"tilt_max\":%d},"
             "\"max_step_deg\":%d,\"last_dx\":%.4f,\"last_dy\":%.4f,\"last_conf\":%.3f,"
             "\"last_delta_deg\":{\"pan\":%.3f,\"tilt\":%.3f},"
             "\"rx_packets\":%lu,\"valid_packets\":%lu,\"invalid_packets\":%lu,"
             "\"duplicate_packets\":%lu,\"holds\":%lu,\"last_error\":\"%s\"}",
             CONFIG_SERVO_UDP_PORT, CONFIG_SERVO_CMD_TIMEOUT_MS,
             s_servo.have_packet ? "true" : "false",
             s_servo.holding ? "true" : "false",
             s_servo.last_state, (long)s_servo.last_seq, (long long)age_ms,
             s_servo.pan_target_deg, s_servo.tilt_target_deg,
             CONFIG_SERVO_PAN_MIN_DEG, CONFIG_SERVO_PAN_MAX_DEG,
             CONFIG_SERVO_TILT_MIN_DEG, CONFIG_SERVO_TILT_MAX_DEG,
             CONFIG_SERVO_MAX_STEP_DEG, s_servo.last_dx, s_servo.last_dy,
             s_servo.last_conf, s_servo.last_delta_pan, s_servo.last_delta_tilt,
             (unsigned long)s_servo.rx_packets, (unsigned long)s_servo.valid_packets,
             (unsigned long)s_servo.invalid_packets, (unsigned long)s_servo.duplicate_packets,
             (unsigned long)s_servo.holds, s_servo.last_error);
    xSemaphoreGive(s_servo_lock);
}

/* ---------------------------------------------------------------- 视觉反馈 v2 接收/转发（UDP 9000） */

typedef struct {
    bool have_packet;
    bool forward_active;
    int64_t last_rx_us;
    int32_t last_seq;
    char task_id[48];
    char session_id[48];
    char target_id[48];
    char observation_id[48];
    double dx;
    double dy;
    double roll;
    double pitch;
    double yaw;
    double area_ratio;
    double confidence;
    bool visible;
    bool identity_ok;
    bool clipped;
    bool valid;
    bool pose_valid;
    int32_t age_ms;
    char last_error[32];
    uint32_t rx_packets;
    uint32_t valid_packets;
    uint32_t invalid_packets;
    uint32_t forwarded_packets;
    uint32_t forward_failures;
} vision_state_t;

static vision_state_t s_vision;
static SemaphoreHandle_t s_vision_lock = NULL;

/* 当前只接收 vision_feedback v2；不驱动舵机，也不把测量值换算成运动指令。 */
static void handle_vision_datagram(const char *json, size_t len, int fwd_sock,
                                   const struct sockaddr_in *fwd_addr)
{
    char type[24] = "";
    char task_id[48] = "";
    char session_id[48] = "";
    char target_id[48] = "";
    char observation_id[48] = "";
    int32_t version = 0, seq = 0, age_ms = -1;
    double dx = 0, dy = 0, roll = 0, pitch = 0, yaw = 0, area_ratio = 0, confidence = 0;
    bool visible = false, identity_ok = false, clipped = false;
    bool valid = false, pose_valid = false;

    bool have_type = json_string(json, "type", type, sizeof(type));
    bool have_version = json_int32(json, "version", &version);
    bool have_seq = json_int32(json, "seq", &seq);
    (void)json_string(json, "task_id", task_id, sizeof(task_id));
    (void)json_string(json, "session_id", session_id, sizeof(session_id));
    (void)json_string(json, "target_id", target_id, sizeof(target_id));
    (void)json_string(json, "observation_id", observation_id, sizeof(observation_id));
    (void)json_number(json, "dx", &dx);
    (void)json_number(json, "dy", &dy);
    (void)json_number(json, "Roll", &roll);
    (void)json_number(json, "Pitch", &pitch);
    (void)json_number(json, "Yaw", &yaw);
    (void)json_number(json, "area_ratio", &area_ratio);
    (void)json_number(json, "confidence", &confidence);
    (void)json_bool(json, "visible", &visible);
    (void)json_bool(json, "identity_ok", &identity_ok);
    (void)json_bool(json, "clipped", &clipped);
    (void)json_bool(json, "valid", &valid);
    (void)json_bool(json, "pose_valid", &pose_valid);
    (void)json_int32(json, "age_ms", &age_ms);

    char err[32] = "";
    if (!have_type || strcmp(type, "vision_feedback") != 0) {
        strcpy(err, "NOT_VISION_FEEDBACK");
    } else if (!have_version || version != 2) {
        strcpy(err, "NOT_VERSION_2");
    } else if (!have_seq) {
        strcpy(err, "NO_SEQ");
    }

    int64_t now_us = esp_timer_get_time();
    uint32_t valid_count = 0;
    xSemaphoreTake(s_vision_lock, portMAX_DELAY);
    s_vision.rx_packets++;
    if (err[0] != '\0') {
        s_vision.invalid_packets++;
        snprintf(s_vision.last_error, sizeof(s_vision.last_error), "%s", err);
        xSemaphoreGive(s_vision_lock);
        ESP_LOGW(TAG, "invalid vision datagram: %s", err);
        return;
    }
    s_vision.have_packet = true;
    s_vision.last_rx_us = now_us;
    s_vision.last_seq = seq;
    snprintf(s_vision.task_id, sizeof(s_vision.task_id), "%s", task_id);
    snprintf(s_vision.session_id, sizeof(s_vision.session_id), "%s", session_id);
    snprintf(s_vision.target_id, sizeof(s_vision.target_id), "%s", target_id);
    snprintf(s_vision.observation_id, sizeof(s_vision.observation_id), "%s", observation_id);
    s_vision.dx = dx;
    s_vision.dy = dy;
    s_vision.roll = roll;
    s_vision.pitch = pitch;
    s_vision.yaw = yaw;
    s_vision.area_ratio = area_ratio;
    s_vision.confidence = confidence;
    s_vision.visible = visible;
    s_vision.identity_ok = identity_ok;
    s_vision.clipped = clipped;
    s_vision.valid = valid;
    s_vision.pose_valid = pose_valid;
    s_vision.age_ms = age_ms;
    s_vision.last_error[0] = '\0';
    s_vision.valid_packets++;
    valid_count = s_vision.valid_packets;
    xSemaphoreGive(s_vision_lock);

    if (fwd_sock >= 0 && fwd_addr != NULL) {
        int sent = (int)sendto(fwd_sock, json, len, 0,
                               (const struct sockaddr *)fwd_addr, sizeof(*fwd_addr));
        xSemaphoreTake(s_vision_lock, portMAX_DELAY);
        if (sent == (int)len) {
            s_vision.forwarded_packets++;
        } else {
            s_vision.forward_failures++;
            snprintf(s_vision.last_error, sizeof(s_vision.last_error), "%s", "FORWARD_FAILED");
        }
        xSemaphoreGive(s_vision_lock);
    }

    if (valid_count % 30 == 1) {
        ESP_LOGI(TAG, "vision seq=%ld valid=%d pose_valid=%d dx=%.4f dy=%.4f",
                 (long)seq, (int)valid, (int)pose_valid, dx, dy);
    }
}

static void vision_udp_task(void *arg)
{
    (void)arg;
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        ESP_LOGE(TAG, "vision UDP socket failed");
        vTaskDelete(NULL);
        return;
    }
    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_port = htons(CONFIG_VISION_UDP_PORT);
    bind_addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(sock, (struct sockaddr *)&bind_addr, sizeof(bind_addr)) < 0) {
        ESP_LOGE(TAG, "vision UDP bind :%d failed", CONFIG_VISION_UDP_PORT);
        close(sock);
        vTaskDelete(NULL);
        return;
    }
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 100 * 1000;
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    int fwd_sock = -1;
    struct sockaddr_in fwd_addr;
    memset(&fwd_addr, 0, sizeof(fwd_addr));
    bool fwd_active = false;
#if CONFIG_VISION_FORWARD_ENABLED
    if (CONFIG_VISION_FORWARD_HOST[0] != '\0') {
        fwd_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        if (fwd_sock < 0) {
            ESP_LOGE(TAG, "vision forward socket failed");
        } else {
            fwd_addr.sin_family = AF_INET;
            fwd_addr.sin_port = htons(CONFIG_VISION_FORWARD_PORT);
            fwd_addr.sin_addr.s_addr = inet_addr(CONFIG_VISION_FORWARD_HOST);
            if (fwd_addr.sin_addr.s_addr == INADDR_NONE) {
                ESP_LOGE(TAG, "invalid vision forward IPv4: %s", CONFIG_VISION_FORWARD_HOST);
                close(fwd_sock);
                fwd_sock = -1;
            } else {
                fwd_active = true;
            }
        }
    } else {
        ESP_LOGW(TAG, "vision forwarding enabled but VISION_FORWARD_HOST is empty");
    }
#endif

    xSemaphoreTake(s_vision_lock, portMAX_DELAY);
    s_vision.forward_active = fwd_active;
    xSemaphoreGive(s_vision_lock);
    ESP_LOGI(TAG, "vision UDP listening on :%d (vision_feedback v2, forward=%s)",
             CONFIG_VISION_UDP_PORT, fwd_active ? "on" : "off");

    char buf[1025];
    while (1) {
        struct sockaddr_in src;
        socklen_t src_len = sizeof(src);
        int n = recvfrom(sock, buf, sizeof(buf) - 1, 0, (struct sockaddr *)&src, &src_len);
        if (n > 0) {
            buf[n] = '\0';
            handle_vision_datagram(buf, (size_t)n, fwd_sock, fwd_active ? &fwd_addr : NULL);
        } else if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
            ESP_LOGW(TAG, "vision recvfrom error: errno=%d", errno);
            vTaskDelay(pdMS_TO_TICKS(100));
        }
    }
}

/* 给 /api/vision 用；调用方保证 buf 足够大。 */
static void vision_status_json(char *buf, size_t buf_len)
{
    xSemaphoreTake(s_vision_lock, portMAX_DELAY);
    int64_t age_ms = -1;
    bool stale = false;
    if (s_vision.have_packet) {
        age_ms = (esp_timer_get_time() - s_vision.last_rx_us) / 1000;
        stale = age_ms > CONFIG_VISION_STALE_MS;
    }
    snprintf(buf, buf_len,
             "{\"ok\":true,\"mode\":\"%s\",\"udp_port\":%d,\"forward_active\":%s,"
             "\"forward_host\":\"%s\",\"forward_port\":%d,\"stale_ms\":%d,"
             "\"have_packet\":%s,\"stale\":%s,\"last_rx_age_ms\":%lld,\"last_seq\":%ld,"
             "\"task_id\":\"%s\",\"session_id\":\"%s\",\"target_id\":\"%s\",\"observation_id\":\"%s\","
             "\"dx\":%.4f,\"dy\":%.4f,\"Roll\":%.3f,\"Pitch\":%.3f,\"Yaw\":%.3f,"
             "\"area_ratio\":%.4f,\"visible\":%s,\"identity_ok\":%s,\"confidence\":%.3f,"
             "\"clipped\":%s,\"valid\":%s,\"pose_valid\":%s,\"age_ms\":%ld,"
             "\"rx_packets\":%lu,\"valid_packets\":%lu,\"invalid_packets\":%lu,"
             "\"forwarded_packets\":%lu,\"forward_failures\":%lu,\"last_error\":\"%s\"}",
             s_vision.forward_active ? "receive_forward" : "receive_only",
             CONFIG_VISION_UDP_PORT, s_vision.forward_active ? "true" : "false",
             CONFIG_VISION_FORWARD_HOST, CONFIG_VISION_FORWARD_PORT, CONFIG_VISION_STALE_MS,
             s_vision.have_packet ? "true" : "false", stale ? "true" : "false",
             (long long)age_ms, (long)s_vision.last_seq,
             s_vision.task_id, s_vision.session_id, s_vision.target_id, s_vision.observation_id,
             s_vision.dx, s_vision.dy, s_vision.roll, s_vision.pitch, s_vision.yaw,
             s_vision.area_ratio, s_vision.visible ? "true" : "false",
             s_vision.identity_ok ? "true" : "false", s_vision.confidence,
             s_vision.clipped ? "true" : "false", s_vision.valid ? "true" : "false",
             s_vision.pose_valid ? "true" : "false", (long)s_vision.age_ms,
             (unsigned long)s_vision.rx_packets, (unsigned long)s_vision.valid_packets,
             (unsigned long)s_vision.invalid_packets, (unsigned long)s_vision.forwarded_packets,
             (unsigned long)s_vision.forward_failures, s_vision.last_error);
    xSemaphoreGive(s_vision_lock);
}

/* ---------------------------------------------------------------- Wi-Fi STA */

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t event_id, void *event_data)
{
    if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *e = (wifi_event_sta_disconnected_t *)event_data;
        ESP_LOGW(TAG, "Wi-Fi disconnected (reason %d), retrying...", e ? e->reason : -1);
        esp_wifi_connect();
    } else if (base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        char ip[16];
        current_ip_str(ip, sizeof(ip));
        ESP_LOGI(TAG, "Got IP: %s", ip);
    }
}

static void wifi_init_sta(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, NULL));

    wifi_config_t wifi_config;
    memset(&wifi_config, 0, sizeof(wifi_config));
    snprintf((char *)wifi_config.sta.ssid, sizeof(wifi_config.sta.ssid), "%s", CONFIG_WIFI_SSID);
    snprintf((char *)wifi_config.sta.password, sizeof(wifi_config.sta.password), "%s", CONFIG_WIFI_PASSWORD);

    if (strlen(CONFIG_WIFI_PASSWORD) == 0) {
        wifi_config.sta.threshold.authmode = WIFI_AUTH_OPEN;
    } else {
        /* 允许 WPA2/WPA3 混合热点按 WPA2 连接 */
        wifi_config.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    }

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());

    ESP_LOGI(TAG, "Wi-Fi STA started, SSID=%s", CONFIG_WIFI_SSID);
}

/* ---------------------------------------------------------------- HTTP 接口 */

static esp_err_t send_json(httpd_req_t *req, const char *json)
{
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_sendstr(req, json);
}

static esp_err_t root_handler(httpd_req_t *req)
{
    char ip[16];
    char buf[320];
    current_ip_str(ip, sizeof(ip));
    snprintf(buf, sizeof(buf),
             "{\"ok\":true,\"service\":\"esp-heartbeat\",\"name\":\"%s\",\"ip\":\"%s\","
             "\"port\":%d,\"uptime_ms\":%lld,\"free_heap\":%u,\"rssi\":%d}",
             CONFIG_DEVICE_NAME, ip, CONFIG_ESP_HTTP_PORT, uptime_ms(),
             (unsigned)esp_get_free_heap_size(), current_rssi());
    return send_json(req, buf);
}

static esp_err_t ping_handler(httpd_req_t *req)
{
    char query[128];
    char seqbuf[32];
    int seq = -1;

    if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
        if (httpd_query_key_value(query, "seq", seqbuf, sizeof(seqbuf)) == ESP_OK) {
            seq = atoi(seqbuf);
        }
    }

    char buf[256];
    snprintf(buf, sizeof(buf),
             "{\"ok\":true,\"type\":\"pong\",\"seq\":%d,\"uptime_ms\":%lld,"
             "\"free_heap\":%u,\"rssi\":%d}",
             seq, uptime_ms(), (unsigned)esp_get_free_heap_size(), current_rssi());
    return send_json(req, buf);
}

static esp_err_t status_handler(httpd_req_t *req)
{
    char ip[16];
    char buf[384];
    current_ip_str(ip, sizeof(ip));
    snprintf(buf, sizeof(buf),
             "{\"ok\":true,\"name\":\"%s\",\"ip\":\"%s\",\"port\":%d,"
             "\"ssid\":\"%s\",\"uptime_ms\":%lld,\"free_heap\":%u,\"rssi\":%d,"
             "\"idf_version\":\"%s\"}",
             CONFIG_DEVICE_NAME, ip, CONFIG_ESP_HTTP_PORT, CONFIG_WIFI_SSID,
             uptime_ms(), (unsigned)esp_get_free_heap_size(), current_rssi(),
             IDF_VER);
    return send_json(req, buf);
}

static esp_err_t servo_handler(httpd_req_t *req)
{
    char buf[1024];
    servo_status_json(buf, sizeof(buf));
    return send_json(req, buf);
}

static esp_err_t vision_handler(httpd_req_t *req)
{
    char buf[1280];
    vision_status_json(buf, sizeof(buf));
    return send_json(req, buf);
}

static void start_http_server(void)
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.server_port = (uint16_t)CONFIG_ESP_HTTP_PORT;
    config.lru_purge_enable = true;

    if (httpd_start(&s_httpd, &config) != ESP_OK) {
        ESP_LOGE(TAG, "httpd_start failed");
        s_httpd = NULL;
        return;
    }

    static const httpd_uri_t uris[] = {
        {.uri = "/", .method = HTTP_GET, .handler = root_handler, .user_ctx = NULL},
        {.uri = "/api/ping", .method = HTTP_GET, .handler = ping_handler, .user_ctx = NULL},
        {.uri = "/api/status", .method = HTTP_GET, .handler = status_handler, .user_ctx = NULL},
        {.uri = "/api/servo", .method = HTTP_GET, .handler = servo_handler, .user_ctx = NULL},
        {.uri = "/api/vision", .method = HTTP_GET, .handler = vision_handler, .user_ctx = NULL},
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); i++) {
        httpd_register_uri_handler(s_httpd, &uris[i]);
    }
    ESP_LOGI(TAG, "HTTP server listening on port %d", CONFIG_ESP_HTTP_PORT);
}

/* ---------------------------------------------------------------- UDP 广播心跳 */

static void heartbeat_task(void *arg)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        ESP_LOGE(TAG, "UDP socket failed");
        vTaskDelete(NULL);
        return;
    }
    int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));

    while (1) {
        char ip[16];
        current_ip_str(ip, sizeof(ip));
        if (ip[0] != '\0' && strcmp(ip, "0.0.0.0") != 0) {
            char msg[300];
            snprintf(msg, sizeof(msg),
                     "{\"type\":\"esp_heartbeat\",\"name\":\"%s\",\"ip\":\"%s\","
                     "\"port\":%d,\"uptime_ms\":%lld,\"rssi\":%d,\"free_heap\":%u}",
                     CONFIG_DEVICE_NAME, ip, CONFIG_ESP_HTTP_PORT, uptime_ms(),
                     current_rssi(), (unsigned)esp_get_free_heap_size());

            struct sockaddr_in dest;
            memset(&dest, 0, sizeof(dest));
            dest.sin_family = AF_INET;
            dest.sin_port = htons(CONFIG_HEARTBEAT_UDP_PORT);
            dest.sin_addr.s_addr = htonl(INADDR_BROADCAST);
            sendto(sock, msg, strlen(msg), 0, (struct sockaddr *)&dest, sizeof(dest));
        }
        vTaskDelay(pdMS_TO_TICKS(CONFIG_HEARTBEAT_INTERVAL_MS));
    }
}

/* ---------------------------------------------------------------- 入口 */

void app_main(void)
{
    ESP_LOGI(TAG, "starting %s (ESP-IDF %s)", CONFIG_DEVICE_NAME, IDF_VER);
    s_servo_lock = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_servo_lock == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    memset(&s_servo, 0, sizeof(s_servo));
    s_servo.holding = true;
    strcpy(s_servo.last_state, "BOOT");
    s_vision_lock = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_vision_lock == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    memset(&s_vision, 0, sizeof(s_vision));

    wifi_init_sta();
    start_http_server();
    xTaskCreate(heartbeat_task, "heartbeat", 4096, NULL, 5, NULL);
#if CONFIG_SERVO_UDP_ENABLED
    xTaskCreate(servo_udp_task, "servo_udp", 4096, NULL, 6, NULL);
#endif
#if CONFIG_VISION_UDP_ENABLED
    xTaskCreate(vision_udp_task, "vision_udp", 4096, NULL, 6, NULL);
#endif
}
