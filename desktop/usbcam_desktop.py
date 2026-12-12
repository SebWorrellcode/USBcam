"""
UsbCam Recorder - Windows desktop app.
Receives 4K H.264 from the UsbCam iPhone app over USB and records an MP4 with a PC mic.
Needs: Python 3 (with tkinter), ffmpeg on PATH (or next to this file), Apple Devices app/iTunes.
Run:  py usbcam_desktop.py
"""
import datetime, os, plistlib, queue, re, shutil, socket, struct, subprocess, sys, threading, time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MUX = ("127.0.0.1", 27015)  # Apple Mobile Device Service (usbmuxd)
NO_MIC = "(no microphone - video only)"


# ---------- USB tunnel ----------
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
        raise RuntimeError("UsbCam app isn't listening (open it on the iPhone)")
    return s


# ---------- ffmpeg helpers ----------
def find_ffmpeg():
    here = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    local = os.path.join(here, "ffmpeg.exe")
    if os.path.exists(local):
        return local
    return shutil.which("ffmpeg") or ""


def list_mics(ff):
    try:
        r = subprocess.run([ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=NOWIN)
    except OSError:
        return []
    text = r.stderr
    names = re.findall(r'"([^"]+)"\s+\(audio\)', text)
    if not names:  # older ffmpeg layout
        sect = text.split("DirectShow audio devices")[-1] if "DirectShow audio devices" in text else ""
        names = [m for m in re.findall(r'"([^"]+)"', sect) if not m.startswith("@device")]
    return list(dict.fromkeys(names))


# ---------- recorder thread ----------
class Recorder(threading.Thread):
    def __init__(self, ff, mic, out, offset_ms, preview, port, q):
        super().__init__(daemon=True)
        self.ff, self.mic, self.out, self.offset = ff, mic, out, offset_ms
        self.preview, self.port, self.q = preview, port, q
        self.stop_evt = threading.Event()

    def log(self, kind, text=""):
        self.q.put((kind, text))

    def run(self):
        try:
            self._run()
        except Exception as e:
            self.log("error", str(e))
        finally:
            self.log("done", self.out)

    def _run(self):
        tun = None
        while not self.stop_evt.is_set():
            try:
                tun = open_tunnel(self.port)
                break
            except (RuntimeError, OSError) as e:
                self.log("status", "Waiting for iPhone: %s" % e)
                self.stop_evt.wait(2)
        if tun is None:
            return
        tun.settimeout(1.0)

        cmd = [self.ff, "-hide_banner", "-y", "-use_wallclock_as_timestamps", "1", "-f", "h264", "-i", "pipe:0"]
        if self.mic:
            cmd += ["-thread_queue_size", "512"]
            if self.offset:
                cmd += ["-itsoffset", str(self.offset / 1000.0)]
            cmd += ["-f", "dshow", "-i", "audio=" + self.mic]
        cmd += ["-map", "0:v", "-c:v", "copy"]
        if self.mic:
            cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "192k", "-shortest"]
        cmd += [self.out]
        logpath = os.path.splitext(self.out)[0] + "-ffmpeg.log"
        logf = open(logpath, "wb")
        ff = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=logf, creationflags=NOWIN)

        pv = None
        if self.preview:
            fp = os.path.join(os.path.dirname(self.ff),
                              os.path.basename(self.ff).lower().replace("ffmpeg", "ffplay"))
            try:
                pv = subprocess.Popen([fp, "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer",
                                       "-flags", "low_delay", "-framedrop", "-window_title", "UsbCam preview",
                                       "-f", "h264", "-i", "pipe:0"],
                                      stdin=subprocess.PIPE, creationflags=NOWIN)
            except OSError:
                self.log("status", "ffplay not found - recording without preview")

        total, t0, last = 0, time.time(), 0
        try:
            while not self.stop_evt.is_set():
                try:
                    d = tun.recv(1 << 20)
                except socket.timeout:
                    continue
                if not d:
                    self.log("status", "iPhone disconnected")
                    break
                try:
                    ff.stdin.write(d)
                except OSError:
                    self.log("status", "ffmpeg stopped unexpectedly (see log file)")
                    break
                if pv:
                    try:
                        pv.stdin.write(d)
                    except OSError:
                        pv = None
                total += len(d)
                if time.time() - last > 0.5:
                    last = time.time()
                    el = int(time.time() - t0)
                    self.log("stats", "Recording %02d:%02d  |  %.0f MB received"
                             % (el // 60, el % 60, total / 1e6))
        finally:
            self.log("status", "Saving file...")
            for f in (ff.stdin,):
                try:
                    f.close()
                except OSError:
                    pass
            try:
                ff.wait(timeout=30)
            except subprocess.TimeoutExpired:
                ff.terminate()
            if pv:
                try:
                    pv.terminate()
                except OSError:
                    pass
            tun.close()
            logf.close()
            if ff.returncode == 0:
                try:
                    os.remove(logpath)
                except OSError:
                    pass


# ---------- GUI ----------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("UsbCam Recorder")
        self.geometry("560x330")
        self.resizable(False, False)
        self.q = queue.Queue()
        self.rec = None

        self.ff_var = tk.StringVar(value=find_ffmpeg())
        self.mic_var = tk.StringVar(value=NO_MIC)
        self.dir_var = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Videos"))
        self.off_var = tk.StringVar(value="0")
        self.prev_var = tk.BooleanVar(value=True)

        f = ttk.Frame(self, padding=14)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="ffmpeg:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(f, textvariable=self.ff_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(f, text="Browse", command=self.pick_ff).grid(row=0, column=2)

        ttk.Label(f, text="Microphone:").grid(row=1, column=0, sticky="w", pady=4)
        self.mic_box = ttk.Combobox(f, textvariable=self.mic_var, state="readonly", values=[NO_MIC])
        self.mic_box.grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(f, text="Refresh", command=self.refresh_mics).grid(row=1, column=2)

        ttk.Label(f, text="Save to:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(f, textvariable=self.dir_var).grid(row=2, column=1, sticky="ew", padx=6)
        ttk.Button(f, text="Browse", command=self.pick_dir).grid(row=2, column=2)

        ttk.Label(f, text="Audio delay (ms):").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Spinbox(f, from_=0, to=2000, increment=10, textvariable=self.off_var, width=8).grid(
            row=3, column=1, sticky="w", padx=6)
        ttk.Checkbutton(f, text="Show live preview", variable=self.prev_var).grid(
            row=4, column=1, sticky="w", padx=6)

        bar = ttk.Frame(f)
        bar.grid(row=5, column=0, columnspan=3, pady=14)
        self.start_btn = ttk.Button(bar, text="Start recording", command=self.start)
        self.start_btn.pack(side="left", padx=6)
        self.stop_btn = ttk.Button(bar, text="Stop & save", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)

        self.status = ttk.Label(f, text="Ready. Plug in the iPhone and open the UsbCam app.", wraplength=520)
        self.status.grid(row=6, column=0, columnspan=3, sticky="w")
        self.stats = ttk.Label(f, text="", foreground="#0a60c0")
        self.stats.grid(row=7, column=0, columnspan=3, sticky="w", pady=4)

        self.refresh_mics()
        self.after(200, self.poll)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def pick_ff(self):
        p = filedialog.askopenfilename(title="Select ffmpeg.exe", filetypes=[("ffmpeg", "ffmpeg.exe")])
        if p:
            self.ff_var.set(p)
            self.refresh_mics()

    def pick_dir(self):
        p = filedialog.askdirectory(initialdir=self.dir_var.get())
        if p:
            self.dir_var.set(p)

    def refresh_mics(self):
        ff = self.ff_var.get()
        mics = list_mics(ff) if ff else []
        self.mic_box["values"] = [NO_MIC] + mics
        if self.mic_var.get() not in self.mic_box["values"]:
            self.mic_var.set(mics[0] if mics else NO_MIC)
        if not ff:
            self.status.config(text="ffmpeg not found. Install it (winget install ffmpeg) or click Browse.")

    def start(self):
        ff = self.ff_var.get()
        if not ff or not os.path.exists(ff):
            messagebox.showerror("ffmpeg missing", "Install ffmpeg (winget install ffmpeg) or Browse to ffmpeg.exe.")
            return
        folder = self.dir_var.get()
        os.makedirs(folder, exist_ok=True)
        out = os.path.join(folder, datetime.datetime.now().strftime("recording-%Y%m%d-%H%M%S.mp4"))
        mic = None if self.mic_var.get() == NO_MIC else self.mic_var.get()
        try:
            off = float(self.off_var.get())
        except ValueError:
            off = 0
        self.rec = Recorder(ff, mic, out, off, self.prev_var.get(), 5000, self.q)
        self.rec.start()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.stats.config(text="")

    def stop(self):
        if self.rec:
            self.rec.stop_evt.set()
            self.stop_btn.config(state="disabled")
            self.status.config(text="Stopping...")

    def poll(self):
        try:
            while True:
                kind, text = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=text)
                elif kind == "stats":
                    self.stats.config(text=text)
                    self.status.config(text="Connected - recording")
                elif kind == "error":
                    self.status.config(text="Error: " + text)
                elif kind == "done":
                    self.start_btn.config(state="normal")
                    self.stop_btn.config(state="disabled")
                    if text and os.path.exists(text):
                        self.status.config(text="Saved: " + text)
                    self.rec = None
        except queue.Empty:
            pass
        self.after(200, self.poll)

    def on_close(self):
        if self.rec:
            self.rec.stop_evt.set()
            self.rec.join(timeout=35)
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
