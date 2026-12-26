idf_component_register(
    SRCS "heartbeat_main.c"
    INCLUDE_DIRS "."
    REQUIRES esp_wifi nvs_flash esp_http_server esp_netif esp_event esp_timer lwip
)
