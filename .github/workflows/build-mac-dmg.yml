name: Build macOS DMG

on:
  push:
    branches: [ main ]
  workflow_dispatch:

jobs:
  build-dmg:
    runs-on: macos-latest
    steps:
      - name: Checkout code
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install dependencies
        run: |
          python3 -m pip install --upgrade pip
          python3 -m pip install PyQt6 pynput pyinstaller

      - name: Build .app
        run: |
          python3 -m PyInstaller --noconfirm --windowed --name "电子教鞭" \
            --osx-bundle-identifier "com.teaching.laserpointer" \
            laser_pointer_mac.py
          /usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "dist/电子教鞭.app/Contents/Info.plist"

      - name: Package .dmg
        run: |
          mkdir -p dist/dmg_staging
          cp -R "dist/电子教鞭.app" dist/dmg_staging/
          ln -s /Applications dist/dmg_staging/Applications
          hdiutil create -volname "电子教鞭" -srcfolder dist/dmg_staging -ov -format UDZO "dist/电子教鞭.dmg"

      - name: Upload DMG artifact
        uses: actions/upload-artifact@v4
        with:
          name: macOS-LaserPointer-DMG
          path: dist/电子教鞭.dmg
