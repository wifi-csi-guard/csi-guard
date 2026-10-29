# tools

펌웨어 개발·디버깅용 도구 (시리얼 CSI 덤프, 수집 속도 측정 등).

## `csi_recv_router_c5.patch`

esp-csi `examples/get-started/csi_recv_router`를 ESP32-C5 + 5GHz Wi-Fi 6 공유기에서 100회/초로 동작하게 고친 변경.
이유는 `firmware/README.md`의 "공유기 ping으로 100회/초 받기" 참고.

- 기준: [espressif/esp-csi](https://github.com/espressif/esp-csi) `8633d67`, ESP-IDF v6.1
- 진단용 설정이 섞여 있다: BSSID 필터 해제, ping 성공/실패 출력(`PING_STATS`), VHT · MU · DCM 수집

```powershell
git clone https://github.com/espressif/esp-csi.git C:\esp\esp-csi
cd C:\esp\esp-csi
git checkout 8633d67
git apply <csi-guard>\firmware\tools\csi_recv_router_c5.patch
Remove-Item -Recurse -Force examples\get-started\csi_recv_router\managed_components -ErrorAction SilentlyContinue
cd examples\get-started\csi_recv_router
idf.py set-target esp32c5
idf.py menuconfig
idf.py build
idf.py -p COM4 flash
```

`menuconfig`에서 바꿀 것 (`sdkconfig`는 패치에 들어 있지 않다):

| 메뉴 | 값 |
|---|---|
| Example Connection Configuration → WiFi SSID / Password | 공유기 |
| Component config → ESP-STDIO → Channel for console output | USB Serial/JTAG Controller (보드를 내장 USB로 연결할 때) |

출력은 시리얼(921600)로 `CSI_DATA,...` 한 줄씩. 공유기 HE 프레임은 `rx_format=4`, `len=490`(서브캐리어 245개).
