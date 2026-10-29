# firmware

ESP32-C5-WROOM-1U 펌웨어 (ESP-IDF v6.1에서 확인). 담당: 김승제

- `rx_collector/` — 수신기: CSI 수집, 적응형 수집 속도(정지 50회/초 ↔ 움직임 500회/초), Pi로 전송
- `tools/` — 시리얼 덤프 등 디버깅 도구

## ESP32-C5 CSI 주의사항
- CSI 설정은 `wifi_csi_acquire_config_t` 사용 (기존 ESP32의 `wifi_csi_config_t`와 다름)
- CSI 데이터 앞 4바이트는 유효하지 않을 수 있음 → 제외
- `rx_channel_estimate_info_vld` 플래그로 유효한 샘플만 사용
- U.FL 외부 안테나를 연결하지 않은 상태로 RF 동작 금지

## 공유기 ping으로 100회/초 받기 (2026-10-29 실측)

esp-csi `csi_recv_router` 예제 기본 설정으로는 5GHz Wi-Fi 6 공유기에서 **초당 1~3개**만 나왔다.
아래를 모두 고친 뒤 공유기 HE 프레임 106회/초가 나왔다.

| 설정 | 값 | 이유 |
|---|---|---|
| `acquire_csi_su` | `true` | 공유기가 ping 응답을 HE SU(Wi-Fi 6)로 보낸다 |
| `acquire_csi_beamformed` | `true` | 공유기가 단말로 빔포밍해서 보낸다. 끄면 ping 응답 CSI가 전부 버려진다 |
| `acquire_csi_vht` · `acquire_csi_mu` · `acquire_csi_dcm` | `true` | 진단 중 함께 켰다. 꼭 필요한지는 미확인 |
| promiscuous 모드 | 켬 (`WIFI_PROMIS_FILTER_MASK_ALL`) | CSI 설정 전에 켰다. 꼭 필요한지는 미확인. 켜면 주변 기기 CSI도 들어오므로 BSSID로 거른다 |
| ping `timeout_ms` | 20 | 기본 1000ms면 응답 하나만 늦어도 ping 루프가 1초 멈춘다 |
| 콘솔 출력 | USB Serial/JTAG | 보드를 내장 USB로 연결할 때. UART0로 두면 CSI 줄이 안 보일 수 있다 |
| `esp_csi_gain_ctrl` | 끔 | IDF v6.1용 라이브러리가 아직 없다 (0.1.5 기준 v6.0까지) |

- ping은 100회/초에서 손실 0이었다.
- 5GHz 레거시 프레임(비콘)의 CSI는 12비트 형식이라 Pi로 보내지 않는다 (`protocol/SPEC.md`).
