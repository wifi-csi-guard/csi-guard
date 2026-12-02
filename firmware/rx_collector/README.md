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

블루투스 Wi-Fi 설정(아래)이 들어간 뒤 처음 빌드할 때는 예전 `sdkconfig`를 한 번 지운다. 예전 파일은 블루투스가 꺼져 있어서 `sdkconfig.defaults`의 새 설정(블루투스 · 1.5MB 앱 영역)이 적용되지 않는다. 첫 빌드 때 `espressif/network_provisioning` 구성요소를 내려받으므로 인터넷이 필요하다.

```powershell
Remove-Item sdkconfig
idf.py set-target esp32c5
```

| menuconfig `csi-guard receiver` | 기본값 |
|---|---|
| Default Wi-Fi SSID / password | 비움. `wifi` 명령으로 저장한 값이 우선 |
| Fixed Pi (or PC) IPv4 address | 비움 (Pi/PC가 보내는 `HELLO`로 자동으로 찾는다) |
| Pi UDP port | 5005 |
| Receiver id | 1 |
| Ping rate | 100 |

## 공유기가 바뀌면: 휴대폰 블루투스로 설정 (USB 없음)

저장된 Wi-Fi가 없거나 20초 안에 연결되지 않으면, 보드가 다시 시작하면서 **3분 동안 블루투스 설정 모드**가 된다. 그동안 측정은 하지 않는다.

1. 휴대폰에 Espressif의 **ESP BLE Provisioning** 앱 (App Store · Play 스토어)
2. 앱에서 기기 추가 → QR 코드 대신 직접 찾기 → **`PROV_CARE_A`** (rx 1 · 2 · 3 = A · B · C)
3. 코드(Proof of Possession) **`wificare`** → 집 Wi-Fi를 고르고 비밀번호 입력
4. 연결에 성공하면 Wi-Fi가 저장되고 보드가 다시 시작해 블루투스를 끈 채 측정을 시작한다. 비밀번호가 틀리면 앱에서 다시 보내면 된다

3분이 지나면 저장된 Wi-Fi로 다시 시도한다 (공유기가 잠깐 꺼졌던 경우). 설정 모드를 다시 띄우려면 전원을 껐다 켠다.
블루투스는 설정할 때만 켜고 측정 중에는 쓰지 않는다 (같은 안테나를 나눠 쓰면 CSI 수집이 끊길 수 있어서).

### USB로 설정 (대신 쓸 수 있음)

USB로 PC에 꽂고 (monitor는 닫고) 일반 PowerShell에서 실행한다. 이름 · 비밀번호를 묻고, 저장 → 재부팅 → 연결 성공/실패를 한 줄로 알려준다.

```powershell
.venv\Scripts\python firmware\tools\set_wifi.py COM4
```

`idf.py monitor`에서 직접 입력해도 된다 (상태 줄에 섞여도 영문 상태로 치고 Enter):

```
csi-guard> wifi IT312-5G 비밀번호
csi-guard> wifi "My WiFi" "pass word"     # 공백이 있으면 따옴표
```

연결이 20초 안에 안 되면 `cannot join ...`이 찍히고 블루투스 설정 모드로 다시 시작한다 (그동안에도 `wifi` 명령은 된다).

## 수신기 여러 대: 자기 응답만 · ping 속도 (재빌드 없음)

promiscuous 모드라 수신기는 **다른 수신기에게 가는** 공유기 ping 응답의 CSI도 받는다. 2026-11-03 집 2.4GHz에서 3대를 함께 켰을 때:

- 수신기마다 225~240개/초가 생기고, 그걸 다시 Wi-Fi로 올리느라 무선이 꽉 차 ESP 안에서 3~9% 버려졌다 (최장 끊김 0.5초)
- 남에게 가는 응답의 CSI는 모양이 달랐다. 가만히 둔 상태에서 앞뒤 프레임과 동떨어진 프레임이 한 개씩 끼어드는 비율이 1대일 때 0%, 3대일 때 25~35%

그래서 **목적지 MAC이 자기인 프레임만** 쓴다. 상태 줄의 `to others`가 버린 남의 응답 수다. 수신기마다 CSI는 자기 ping 속도만큼 나온다. 속도는 monitor 또는 시리얼 콘솔에서 바꾼다:

```
csi-guard> ping          # 지금 값 보기
csi-guard> ping 50       # 저장 후 재부팅
```

값은 Wi-Fi처럼 NVS에 남아 다시 플래시해도 유지된다. Pi는 100Hz로 리샘플링하고 CNN은 25Hz로 줄여 쓰므로 50회/초 이상이면 판정에는 충분하다. 3대 × 100회/초에서 버림이 남으면 낮춘다.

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
  - 3대 동시 (ping 100): 수신기마다 225~240/s, ESP 안 버림 426~1302 / 60초, 1초 수신량 40~550/s로 출렁, 최장 끊김 0.56초, 남의 응답이 섞여 튀는 프레임 25~35% → 위 '수신기 여러 대' 절
- `esp_time_us`는 아직 ESP 로컬 시각이다. 수신기 3대 동기화(공유기 TSF)는 다음 단계.
