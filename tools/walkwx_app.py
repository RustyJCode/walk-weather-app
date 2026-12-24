"""What PyInstaller turns into walkwx.exe (see .github/workflows/build.yml):

    pyinstaller --onefile --windowed --name walkwx --paths . --collect-all tzdata \\
        --hidden-import walkwx.gui tools/walkwx_app.py
"""
import sys

from walkwx.app import main

if __name__ == "__main__":
    sys.exit(main())
