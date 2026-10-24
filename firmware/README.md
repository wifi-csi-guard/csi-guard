# firmware

ESP32-C5-WROOM-1U 펌웨어 (ESP-IDF v5.5 이상, v6.0 권장). 담당: 김승제

- `rx_collector/` — 수신기: CSI 수집, 적응형 수집 속도(정지 50회/초 ↔ 움직임 500회/초), Pi로 전송
- `tools/` — 시리얼 덤프 등 디버깅 도구

## ESP32-C5 CSI 주의사항
- CSI 설정은 `wifi_csi_acquire_config_t` 사용 (기존 ESP32의 `wifi_csi_config_t`와 다름)
- CSI 데이터 앞 4바이트는 유효하지 않을 수 있음 → 제외
- `rx_channel_estimate_info_vld` 플래그로 유효한 샘플만 사용
- U.FL 외부 안테나를 연결하지 않은 상태로 RF 동작 금지
