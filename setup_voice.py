"""Downloads the offline voice model (about 120 MB) into the models folder."""
import os
import shutil
import ssl
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = ["kokoro-v1.0.int8.onnx", "voices-v1.0.bin"]

# Python.org's macOS build ships without the system root certificates, so use
# the bundle that ships with certifi (already a dependency of the app).
try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except Exception:
    SSL_CONTEXT = ssl.create_default_context()

os.makedirs(os.path.join(HERE, "models"), exist_ok=True)
for name in FILES:
    path = os.path.join(HERE, "models", name)
    if os.path.exists(path):
        print(f"{name}: already downloaded")
        continue
    print(f"Downloading {name} ...")
    with urllib.request.urlopen(BASE + name, context=SSL_CONTEXT, timeout=120) as source:
        with open(path + ".part", "wb") as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
    os.replace(path + ".part", path)
print("Done. Restart Rose, then choose an 'Offline natural voice' in the voice list.")
