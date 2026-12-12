# UsbCam

Use an iPhone as a 4K webcam over **USB** and record it on a Windows PC with a PC microphone.
Free and open source; nothing is stored on the phone.

- **iPhone app** (`Sources/`): captures 4K/30, hardware H.264 at 60 Mbps, serves it on TCP port 5000.
- **Windows app** (`desktop/usbcam_desktop.py`): connects to the phone through the Apple USB service
  (usbmuxd), pipes the video plus your mic into ffmpeg, and saves an MP4. Includes a live preview.
- `desktop/receiver_cli.py` is the same receiver as a command-line tool.

## Requirements
- Windows PC with the **Apple Devices** app (or iTunes) installed
- [ffmpeg](https://ffmpeg.org) (`winget install ffmpeg`)
- iPhone with Developer Mode on (tested design target: iPhone 14 Pro Max)

## Install
1. Go to **Releases** and download `UsbCam.ipa` and `UsbCamRecorder.exe`.
2. Install the `.ipa` on your iPhone with [Sideloadly](https://sideloadly.io) using a free Apple ID
   (the app expires after 7 days; re-run Sideloadly to renew). Then trust it in
   Settings > General > VPN & Device Management.
3. Run `UsbCamRecorder.exe` (Windows SmartScreen may warn because it is unsigned),
   or `py desktop/usbcam_desktop.py`.

## Use
1. Plug in the iPhone, unlock it, tap **Trust**, open **UsbCam** (hold it in landscape).
2. In the Windows app pick your microphone and click **Start recording**.
3. Clap once to check sync; use the audio delay box to correct drift. Click **Stop & save**.

## Build from source
Pushing a tag such as `v0.1.0` runs `.github/workflows/release.yml`, which builds the unsigned IPA
(macOS runner, via XcodeGen) and the Windows exe (PyInstaller) and attaches both to a GitHub Release.

## Status
Experimental and not yet tested on a wide range of devices. Issues and pull requests welcome.

## License
MIT
