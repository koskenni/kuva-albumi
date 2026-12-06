"""kuva-publish: run publish.sh (copy the pictures to the web server and
build the gallery there)."""
import os
import sys
from pathlib import Path


def main():
    script = Path(__file__).resolve().parent / "publish.sh"
    os.execvp("sh", ["sh", str(script), *sys.argv[1:]])


if __name__ == "__main__":
    main()
