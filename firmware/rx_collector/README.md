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

## 수신기 여러 대: ping 속도 (재빌드 없음)

수신기는 공유기가 보내는 프레임이면 다른 수신기에게 가는 ping 응답의 CSI도 받는다. 그래서 공유기 하나에 수신기 N대가 각각 100회/초로 ping하면 수신기마다 약 100×N개/초가 생기고, 그걸 다시 Wi-Fi로 올리느라 무선이 꽉 차서 ESP 안에서 버려진다 (2026-11-03 집 2.4GHz에서 3대: 수신기마다 225~240개/초, 3~9% 버림, 0.5초 끊김).

**수신기 N대면 각 보드를 `ping 100/N`(3대면 34)으로 둔다.** 수신기마다 여전히 약 100개/초가 들어온다. monitor 또는 시리얼 콘솔에서:

```
csi-guard> ping          # 지금 값 보기
csi-guard> ping 34       # 저장 후 재부팅
```

한 대만 켜고 쓸 때는 `ping 100`으로 되돌린다. 값은 Wi-Fi처럼 NVS에 남아 다시 플래시해도 유지된다.

## 받는 PC/Pi

`python firmware/tools/csi_live.py --udp 5005` (화면). 1초마다 `HELLO`를 뿌리고, ESP는 그것을 보낸 IP로 보낸다. 받는 쪽은 한 대만 켠다. (`pi.ingest.server`(#3)는 아직 `HELLO`를 보내지 않는다.)

Windows는 처음 한 번 방화벽을 연다 (관리자 PowerShell). Python 허용 창에서 한쪽 네트워크 종류(공용/개인)만 고르면 다른 쪽 Wi-Fi에서 조용히 막힌다.

```powershell
New-NetFirewallRule -DisplayName "csi-guard UDP 5005" -Direction Inbound -Protocol UDP -LocalPort 5005 -Action Allow -Profile Private,Public
```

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
| `sent`는 100인데 PC가 못 받음 | PC 방화벽 (위 규칙) |
| `ping ok 0 lost 50` | 공유기가 ping에 답하지 않음 (아이폰 핫스팟에서 확인). CSI도 0 |

## 보드 목록

보드에 rx_id 번호 스티커를 붙여 둔다. COM 번호는 PC마다 다를 수 있다.

| 보드 | rx_id | MAC | 펌웨어 올린 날 | 확인 |
|---|---|---|---|---|
| (a) | 1 | `d0:cf:13:ec:42:a8` | 2026-10-29 | `IT312-5G`, HE-SU 245개 100/s, 무선 수신 |
| (b) | 2 | `d0:cf:13:e5:d0:64` | 2026-10-30 | `IT312-5G`, HE-SU 245개 100/s, 무선 수신 |
| (c) | 3 | `d0:cf:13:e5:29:60` | 2026-10-30 | `IT312-5G`, HE-SU 245개 약 98/s, 무선 수신 |

보드 하나씩만 연결해서 확인했다. 3대 동시 동작은 아직.

## 확인 기록

- 2026-10-29 (보드 1대, 5GHz 채널 161, PC는 같은 공유기에 Wi-Fi 연결, 고정 IP 버전): 100 frames/s, UDP 손실 0, 무효 0, 150초 동안 13620개 보내고 ESP 내부 버림 4개 (0.03%).
- 2026-10-29 (Wi-Fi 저장 · HELLO · 형식 자동 선택 버전):
  - `IT312-5G` (5GHz 161): HE-SU 245개 100/s, ping 손실 0, HELLO로 PC를 찾아 100/s 전송
  - `IT312-2.4G`로 잡혔을 때도 HE-SU 245개 100/s
  - 아이폰 핫스팟 (5GHz 161): Wi-Fi 저장 · 연결, HELLO 수신(기기 간 통신 됨)은 됐지만 **ping 응답 0 → CSI 0**. 해결안: ping이 안 될 때 PC/Pi가 ESP로 작은 패킷을 보내 공유기가 전달하게 한다 (미구현)
- 2026-11-03 (노승민, 집 ipTIME N704BCM, **2.4GHz 전용** → 채널 5, HT 114개, ESP-IDF v6.0.1로 빌드):
  - 1대씩: 3대 모두 104/s, UDP 손실 0, 무효 0, 최장 끊김 0.05초
  - 3대 동시 (ping 100): 수신기마다 225~240/s, ESP 안 버림 426~1302 / 60초, 1초 수신량 40~550/s로 출렁, 최장 끊김 0.56초 → 위 `ping` 절
- `esp_time_us`는 아직 ESP 로컬 시각이다. 수신기 3대 동기화(공유기 TSF)는 다음 단계.
