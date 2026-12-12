# PyInstaller spec for PIPO (one-folder build). Build:  pyinstaller packaging\pipo.spec --noconfirm
# The Whisper model is NOT bundled: it is downloaded on first use (~145 MB) to the Hugging Face cache.
from PyInstaller.utils.hooks import collect_all, collect_data_files

datas, binaries, hiddenimports = [], [], []
for pkg in ("faster_whisper", "ctranslate2", "sounddevice", "_sounddevice_data", "webrtcvad", "edge_tts",
            "miniaudio", "ddgs", "pyttsx3", "send2trash", "tokenizers", "onnxruntime", "primp", "lxml"):
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hiddenimports += h
    except Exception as exc:  # optional packages
        print("skip", pkg, exc)
datas += [("../pipo/server/static", "pipo/server/static")]
hiddenimports += ["pyttsx3.drivers", "pyttsx3.drivers.sapi5", "comtypes.client", "uvicorn.logging",
                  "uvicorn.loops.auto", "uvicorn.protocols.http.auto", "uvicorn.protocols.websockets.auto",
                  "uvicorn.lifespan.on", "webrtcvad", "_webrtcvad"]

a = Analysis(["pipo_launcher.py"], pathex=[".."], binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=["tkinter", "matplotlib", "torch", "tensorflow", "PyQt5", "IPython"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PIPO", console=True, icon=None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="PIPO")
