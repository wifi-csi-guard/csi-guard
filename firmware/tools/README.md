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

## `csi_live.py` — 실시간 CSI 보기

수신기(rx_id)마다 열 하나씩, 서브캐리어 × 시간 진폭 히트맵, 움직임 지수(0.5초 창의 std/mean 평균), 초당 프레임 수 · 손실을 그린다. 보통은 `--udp 5005`로 `rx_collector` 펌웨어에서 무선으로 받는다 (사용 순서와 화면 읽는 법은 루트 `README.md`의 "빠른 시작"). `--port`는 위 예제 펌웨어의 시리얼 출력용이다.

```powershell
pip install -e ".[tools]"                                   # pyserial, matplotlib
python firmware/tools/csi_live.py --port COM4               # 실시간 창
python firmware/tools/csi_live.py --port COM4 --save run1.txt   # 원본 줄도 저장
python firmware/tools/csi_live.py --file run1.txt --png out.png # 저장한 것 다시 그리기
python firmware/tools/csi_live.py --udp 5005                # rx_collector 펌웨어에서 무선으로 (1초마다 HELLO를 뿌려 ESP가 이 PC를 찾게 한다)
```

- `idf.py monitor`를 먼저 닫는다 (포트는 한 프로그램만 연다).
- 포트를 열 때 보드를 리셋하지 않는다 (DTR/RTS를 내린 채 연다).
- 2026-10-29 확인: COM4에서 99.8 frames/s, 화면 갱신 1회 약 160ms.
- 2026-10-30: 수신기 3열 화면 갱신 1회 약 290ms (약 2~3회/초).
