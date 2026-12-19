"""One-time setup for the English tessdata_fast model."""

import hashlib
from urllib.request import urlopen

from backend.core.config import Settings

URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/eng.traineddata"
SHA256 = "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"


def main() -> None:
    target = Settings().data_dir / "tessdata" / "eng.traineddata"
    if target.exists():
        payload = target.read_bytes()
    else:
        with urlopen(URL, timeout=60) as response:
            payload = response.read()
    if hashlib.sha256(payload).hexdigest() != SHA256:
        raise ValueError("Unexpected English model checksum. No files changed.")
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    print("Verified", target)


if __name__ == "__main__":
    main()
