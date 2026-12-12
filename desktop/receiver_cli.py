#!/usr/bin/env python3
"""
Receives 4K H.264 from the UsbCam iPhone app over USB and records it to MP4
together with a PC microphone. Needs: Python 3, ffmpeg (free), and the Apple
Devices app (or iTunes) installed. No pip packages required.

  py receiver.py --list-mics
  py receiver.py --mic "Microphone (Your Device Name)"
Press Ctrl+C to stop and save.
"""
import argparse, datetime, plistlib, socket, struct, subprocess, sys, time

MUX = ("127.0.0.1", 27015)  # Apple Mobile Device Service (usbmuxd) on Windows


def _recv(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            raise ConnectionError("usbmuxd closed the connection")
        buf += c
    return buf


def _send(s, msg):
    body = plistlib.dumps(msg)
    s.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)


def _read(s):
    length = struct.unpack("<IIII", _recv(s, 16))[0]
    return plistlib.loads(_recv(s, length - 16))


def open_tunnel(port):
    s = socket.create_connection(MUX, timeout=5)
    _send(s, {"MessageType": "ListDevices", "ClientVersionString": "usbcam", "ProgName": "usbcam"})
    devs = _read(s).get("DeviceList", [])
    s.close()
    usb = [d for d in devs if d.get("Properties", {}).get("ConnectionType") == "USB"]
    if not usb:
        raise RuntimeError("no iPhone found over USB (plug in, unlock, tap Trust)")
    s = socket.create_connection(MUX, timeout=5)
    _send(s, {"MessageType": "Connect", "ClientVersionString": "usbcam", "ProgName": "usbcam",
              "DeviceID": usb[0]["DeviceID"], "PortNumber": socket.htons(port)})
    r = _read(s)
    if r.get("Number") != 0:
        raise RuntimeError("UsbCam app isn't listening (is it open on the iPhone?)")
    s.settimeout(None)
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mic", help='dshow mic name, e.g. "Microphone (USB Audio Device)"')
    ap.add_argument("--list-mics", action="store_true")
    ap.add_argument("--out", default=datetime.datetime.now().strftime("recording-%Y%m%d-%H%M%S.mp4"))
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--offset", type=float, default=0, help="delay audio by this many ms (sync tweak)")
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args()

    if a.list_mics:
        subprocess.run([a.ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"])
        return

    print("Waiting for the iPhone app...")
    while True:
        try:
            tun = open_tunnel(a.port)
            break
        except (RuntimeError, OSError) as e:
            print("  ", e)
            time.sleep(2)
    print("Connected. Recording to", a.out, "- press Ctrl+C to stop.")

    cmd = [a.ffmpeg, "-hide_banner", "-y", "-use_wallclock_as_timestamps", "1", "-f", "h264", "-i", "pipe:0"]
    if a.mic:
        cmd += ["-thread_queue_size", "512"]
        if a.offset:
            cmd += ["-itsoffset", str(a.offset / 1000.0)]
        cmd += ["-f", "dshow", "-i", "audio=" + a.mic]
    cmd += ["-map", "0:v", "-c:v", "copy"]
    if a.mic:
        cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += [a.out]
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    pv = None
    if not a.no_preview:
        try:
            pv = subprocess.Popen([a.ffmpeg.replace("ffmpeg", "ffplay"), "-hide_banner", "-loglevel", "error",
                                   "-fflags", "nobuffer", "-flags", "low_delay", "-framedrop",
                                   "-f", "h264", "-i", "pipe:0"], stdin=subprocess.PIPE)
        except OSError:
            print("ffplay not found; continuing without preview.")

    try:
        while True:
            d = tun.recv(1 << 20)
            if not d:
                print("iPhone disconnected.")
                break
            ff.stdin.write(d)
            if pv:
                try:
                    pv.stdin.write(d)
                except OSError:
                    pv = None  # preview window closed
    except KeyboardInterrupt:
        print("\nStopping...")
    except OSError as e:
        print("ffmpeg stopped:", e)
    finally:
        try:
            ff.stdin.close()
        except OSError:
            pass
        try:
            ff.wait(timeout=30)
        except subprocess.TimeoutExpired:
            ff.terminate()
        if pv:
            pv.terminate()
        print("Saved", a.out)


if __name__ == "__main__":
    main()
