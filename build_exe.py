"""Build the Windows x64 one-file application using PyInstaller 6.22.3."""
from pathlib import Path
import os
import sys
import subprocess

if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    import playwright
    from desk import QApplication, icon, VERSION
    app = QApplication([])
    build = Path("build")
    build.mkdir(exist_ok=True)
    ico = build / "StockWatch.ico"
    if not icon().pixmap(64, 64).save(str(ico), "ICO"):
        raise RuntimeError("Could not create app icon")
    version = build / "version.txt"
    v = tuple(map(int, VERSION.split("."))) + (0,)
    version.write_text(f"""VSVersionInfo(
        ffi=FixedFileInfo(filevers={v},prodvers={v},mask=63,flags=0,OS=262148,fileType=1,subtype=0,date=(0,0)),
        kids=[StringFileInfo([StringTable('040904B0',[
        StringStruct('ProductName','StockWatch'), StringStruct('FileDescription','StockWatch'),
        StringStruct('FileVersion','{VERSION}'), StringStruct('ProductVersion','{VERSION}'),
        StringStruct('OriginalFilename','StockWatch.exe')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])""", encoding="utf8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile",
                    "--windowed", "--noupx", "--name", "StockWatch", "--icon", str(ico),
                    "--runtime-tmpdir", r"%LOCALAPPDATA%\StockWatch\unpack",
                    "--version-file", str(version), "--collect-data", "tzdata",
                    "--add-binary", str(Path(playwright.__file__).parent / "driver/node.exe") + ";playwright/driver",
                    "desk.py"], check=True)
