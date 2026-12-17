#!/bin/sh
# Builds "Hermes FX.app" on a Mac. Run once:  ./build_app.sh
# Needs Python 3 from python.org (it includes the window toolkit).
set -e
cd "$(dirname "$0")"
python3 -c "import tkinter" || { echo "This Python has no tkinter. Install Python from python.org."; exit 1; }
python3 -m pip install --quiet --upgrade pyinstaller
python3 -m PyInstaller --noconfirm --windowed --name "Hermes FX" \
    --osx-bundle-identifier com.fxstop.app fx_app.py
echo
echo "Built: $(pwd)/dist/Hermes FX.app  - drag it to Applications."
