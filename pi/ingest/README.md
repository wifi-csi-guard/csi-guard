# ingest

ESP 메시지 수신과 데이터 로더. 담당: 노승민

| 파일 | 역할 |
|---|---|
| `server.py` | UDP 수신 서버. 수신기별 프레임 버퍼, 손실(seq 빈틈) · 무효 패킷 집계, 끊김 감지 |
| `hello.py` | 1초마다 `HELLO`를 `255.255.255.255:5006`으로 브로드캐스트 (SPEC v1.2). ESP는 이걸 보낸 IP로 데이터를 보낸다 |
| `esp.py` | ESP 패킷 → `CsiFrame` (시각 · seq 순환 보정) |
| `wifall.py` | WiFall CSV → `CsiRecording` |

## 실행

하드웨어 없이 가짜 ESP(`pi/sim/fake_esp.py`)로 전체 흐름을 확인할 수 있다.

```
# 터미널 1 — 수신 서버
python -m pi.ingest.server --port 5005

# 터미널 2 — 가짜 ESP 3대, 6초 뒤 3번 수신기를 끊어 끊김 감지 확인
python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --rx 1 2 3 --stop-rx 3 --stop-after 6 --truth truth.csv
```

실제 ESP(`firmware/rx_collector`)는 서버가 보내는 `HELLO`로 서버 IP를 찾는다. 같은 공유기에 연결만 하면 되고, Windows는 UDP 5005 방화벽 허용이 필요하다(`firmware/rx_collector/README.md`). `--no-hello`는 HELLO를 끈다.

서버는 1초마다 수신기별 수신 속도 · 손실 · 무효 패킷 수를 출력하고, 10초(`--timeout`) 동안 메시지가 없으면 `DISCONNECTED`를 출력한다.

## 시각

- `CsiFrame.t`는 ESP 시각(수신기마다 따로)이다.
- 수신기 3대 시각 동기화는 미정이라, Pi 수신 시각을 `frame.meta["host_t"]`에 함께 저장하고 `IngestCore.snapshot()`은 이 값으로 수신기를 맞춘다.
- 가짜 ESP는 수신기 3대가 같은 클립을 같은 타이밍에 보낸다(WiFall은 클립당 수신기 1대).
