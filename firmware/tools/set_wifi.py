"""Set the Wi-Fi of an rx_collector board over USB and report whether it joined.

    python firmware/tools/set_wifi.py COM4

Asks for the SSID and password, sends `wifi <ssid> <password>` to the board's
console, waits through the restart and prints one result line. Close
`idf.py monitor` first; only one program can hold the port.
"""
from __future__ import annotations

import argparse
import getpass
import re
import time

import serial

JOIN_TIMEOUT_S = 40  # the firmware reports "cannot join" after 20 s


def quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_port(port: str) -> serial.Serial:
    s = serial.Serial(baudrate=115200, timeout=0.2)
    s.dtr = s.rts = False  # don't reset the board when opening
    s.port = port
    s.open()
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", help="e.g. COM4")
    args = ap.parse_args()

    ssid = input("Wi-Fi 이름 (SSID): ").strip()
    password = getpass.getpass("비밀번호 (없으면 Enter, 화면에 안 보임): ")
    if not ssid:
        raise SystemExit("SSID가 비어 있습니다")
    cmd = f"wifi {quote(ssid)}" + (f" {quote(password)}" if password else "")

    s = open_port(args.port)
    s.reset_input_buffer()
    s.write(b"\r\n" + cmd.encode("utf-8") + b"\r\n")

    text, saved = "", False
    deadline = time.time() + JOIN_TIMEOUT_S
    while time.time() < deadline:
        try:
            text += s.read(4096).decode("utf-8", "replace")
        except serial.SerialException:
            # the board restarts after saving and its USB port disappears for a moment
            s.close()
            time.sleep(1)
            try:
                s = open_port(args.port)
            except serial.SerialException:
                pass
            continue
        if not saved and "saved Wi-Fi" in text:
            saved = True
            print("저장했습니다. ESP 재부팅 중...")
            text = ""  # only look at what comes after the restart
        if saved and (m := re.search(r"joined, router (\S+)", text)):
            st = re.findall(r"router/s:.*", text)
            print(f"연결 성공: \"{ssid}\", 공유기 {m.group(1)}")
            if st:
                print("상태:", st[-1])
            break
        if saved and "cannot join" in text:
            print(f"연결 실패: \"{ssid}\"에 20초 안에 못 붙었습니다. 이름/비밀번호를 확인하고 다시 실행하세요.")
            break
    else:
        print("저장 확인 실패: 응답이 없습니다." if not saved else "시간 초과: 연결 결과를 못 받았습니다.")
    s.close()


if __name__ == "__main__":
    main()
