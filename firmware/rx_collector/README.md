# rx_collector

수신기 펌웨어 (ESP-IDF 프로젝트). 수신기 3대에 같은 펌웨어를 올리고 장치 ID만 다르게 설정한다.

공유기에 ping(기본 100회/초) → 공유기 HE 응답의 CSI(서브캐리어 245개)만 골라 → `protocol/SPEC.md` v1.1 형식으로 Pi에 UDP 전송. 1초마다 HEARTBEAT. 시리얼에는 1초마다 상태 한 줄만 찍는다.

```powershell
cd firmware\rx_collector
idf.py set-target esp32c5
idf.py menuconfig    # Example Connection Configuration: SSID/비밀번호, csi-guard receiver: rx_id
idf.py build
idf.py -p COM4 flash monitor
```

| menuconfig `csi-guard receiver` | 기본값 |
|---|---|
| Fixed Pi (or PC) IPv4 address | 비움 (Pi/PC가 보내는 `HELLO`로 자동으로 찾는다) |
| Pi UDP port | 5005 |
| Receiver id | 1 (보드마다 1 · 2 · 3) |
| Ping rate | 100 |

받는 쪽: `python firmware/tools/csi_live.py --udp 5005` (화면) 또는 `python -m pi.ingest.server` (#3).

2026-10-29 확인 (보드 1대, 5GHz 채널 161, PC는 같은 공유기에 Wi-Fi 연결): 100 frames/s, UDP 손실 0, 무효 0, 150초 동안 13620개 보내고 ESP 내부 버림 4개 (0.03%).

- `esp_time_us`는 아직 ESP 로컬 시각이다. 수신기 3대 동기화(공유기 TSF)는 다음 단계.
- `VALID` 플래그는 `rx_channel_estimate_info_vld`에서 온다. 실측에서 0이 나오면 Pi가 전부 버리므로 `csi_live.py` 제목의 `invalid` 수를 먼저 본다.
