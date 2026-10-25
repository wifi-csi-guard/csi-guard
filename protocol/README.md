# protocol

ESP → Pi 메시지 형식. 펌웨어와 Pi 코드가 함께 참조한다.
**형식을 바꿀 때는 firmware/와 pi/ingest/를 같은 PR에서 함께 수정한다.**

- `SPEC.md` — 바이트 형식 명세 (v1 초안, UDP 5005)
- `csi_packet.h` — 펌웨어용 C 구조체
- `codec.py` — Pi용 인코드/디코드 (표준 라이브러리만 사용)

## 데이터 흐름

```
ESP ──UDP──▶ codec.decode() ──▶ CsiPacket ──▶ pi/ingest/esp.py ──▶ CsiFrame ──▶ 이후 처리
WiFall CSV ──────────────────────────────▶ (로더) ──────────────▶ CsiFrame
```

`CsiFrame`(`pi/common/frame.py`)이 표준 형식이다. 로더 뒤의 코드는 `CsiFrame`만 사용하고,
원본 형식(CSV 열, ESP 필드)을 직접 읽지 않는다. 그래서 데이터 출처가 바뀌어도 로더만 고치면 된다.

## 테스트

```
python -m pytest tests/test_protocol.py
```
