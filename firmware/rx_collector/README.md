# rx_collector

수신기 펌웨어 (ESP-IDF 프로젝트). 수신기 3대에 같은 펌웨어를 올리고 장치 ID만 다르게 설정한다.

공유기에 ping(기본 100회/초) → 공유기 응답의 CSI 중 가장 많은 형식 하나만 골라 → `protocol/SPEC.md` 형식으로 Pi에 UDP 전송. 1초마다 HEARTBEAT.

## 빌드 · 플래시 (보드마다 한 번)

```powershell
cd firmware\rx_collector
idf.py set-target esp32c5
idf.py menuconfig    # csi-guard receiver: rx_id (보드마다 1 · 2 · 3), 기본 Wi-Fi(선택)
idf.py build
idf.py -p COM4 flash monitor
```

| menuconfig `csi-guard receiver` | 기본값 |
|---|---|
| Default Wi-Fi SSID / password | 비움. `wifi` 명령으로 저장한 값이 우선 |
| Fixed Pi (or PC) IPv4 address | 비움 (Pi/PC가 보내는 `HELLO`로 자동으로 찾는다) |
| Pi UDP port | 5005 |
| Receiver id | 1 |
| Ping rate | 100 |

## 공유기가 바뀌면 (재빌드 없음)

USB로 PC에 꽂고 (monitor는 닫고) 일반 PowerShell에서 실행한다. 이름 · 비밀번호를 묻고, 저장 → 재부팅 → 연결 성공/실패를 한 줄로 알려준다.

```powershell
.venv\Scripts\python firmware\tools\set_wifi.py COM4
```

`idf.py monitor`에서 직접 입력해도 된다 (상태 줄에 섞여도 영문 상태로 치고 Enter):

```
csi-guard> wifi IT312-5G 비밀번호
csi-guard> wifi "My WiFi" "pass word"     # 공백이 있으면 따옴표
```

연결이 20초 안에 안 되면 `cannot join ... Type: wifi <ssid> <password>`가 찍힌다 (뒤에서 계속 재시도).

## 받는 PC/Pi

`python firmware/tools/csi_live.py --udp 5005` (화면) 또는 `python -m pi.ingest.server` (#3). 둘 다 1초마다 `HELLO`를 뿌리고, ESP는 그것을 보낸 IP로 보낸다. 받는 쪽은 한 대만 켠다.

## 시리얼 상태 줄 (1초마다)

```
router/s: legacy=4 HE-SU=100 | other MACs 12 | send HE-SU 245 sub | ping ok 100 lost 0 | sent 100/s, dropped 0 | -> 192.168.50.207
```

| 증상 | 의미 |
|---|---|
| `router/s: none`, `ping ok 0` | 공유기에 연결 안 됨, 또는 ping을 막는 공유기 |
| `ping ok`는 높은데 `router/s`가 `legacy`뿐 | 공유기 응답에서 CSI가 안 나옴 (형식 미지원) |
| `send choosing format` 그대로 | 레거시 말고는 CSI가 100개도 안 들어옴 |
| `-> waiting for HELLO` | PC/Pi 뷰어가 꺼져 있거나, 공유기가 기기 간 통신을 막음 |
| `sent`는 100인데 PC가 못 받음 | PC 방화벽에서 Python 허용 |

## 확인 기록

- 2026-10-29 (보드 1대, 5GHz 채널 161, PC는 같은 공유기에 Wi-Fi 연결, 고정 IP 버전): 100 frames/s, UDP 손실 0, 무효 0, 150초 동안 13620개 보내고 ESP 내부 버림 4개 (0.03%).
- `esp_time_us`는 아직 ESP 로컬 시각이다. 수신기 3대 동기화(공유기 TSF)는 다음 단계.
